"""Backtesting endpoints for the BTST screen.

Price data is real Alpaca daily bars when available (equities and crypto), with
the deterministic synthetic generator as the offline fallback. Each response
carries `source` so the screen can say which one it is looking at instead of
implying real-market results either way.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Query

from ...schemas.backtest import BacktestRequest, OptimizationRequest, VolSurfaceResponse
from ...services import stake
from ...services.backtest import service, strategies, trials
from ...services.backtest import volsurface as vs
from ...services.qlib_model import service as qlib_model_service

router = APIRouter()


def _strategy_payload(key: str, spec: dict) -> dict:
    return {
        "id": key,
        "name": spec["name"],
        "description": spec["description"],
        "default_params": spec["default_params"],
        "grid": spec["grid"],
        "asset_class": spec.get("asset_class", "equity"),
        "live": bool(spec.get("live")),
        # Research rules read a signal a person refreshes (the qlib scores):
        # backtestable, never proposed, and not reviewed by the nightly loop.
        "research": bool(spec.get("research")),
        "panel": bool(spec.get("panel")),
        "symbol": spec.get("symbol"),
    }


@router.get("/strategies")
def list_strategies() -> dict:
    return {
        "strategies": [
            _strategy_payload(key, spec) for key, spec in strategies.STRATEGIES.items()
        ]
    }


@router.get("/strategies/status")
def strategies_status() -> dict:
    """Verdict of the nightly review and the last accepted walk-forward params."""
    from ...db import get_session
    from ...db.models import StrategyState
    from ...services import live_edge

    session = get_session()
    try:
        rows = {row.name: row for row in session.query(StrategyState).all()}
        ledger = trials.summary_by_strategy()
        # What each rule actually realised, replayed from the trade log: the
        # half of the verdict the nightly review weighs against the backtest.
        tape = live_edge.scorecard()["strategies"]
        out = [
            _status_row(key, spec, rows.get(key), ledger, tape)
            for key, spec in strategies.STRATEGIES.items()
        ]
        # A funded challenger (`breakout#2`) is a rule in its own right — a
        # parent that doubled its bankroll paid for it — so it is listed beside
        # its parent rather than hidden inside the parent's row.
        for name, row in sorted(rows.items()):
            base = strategies.base_id(name)
            if base == name or base not in strategies.STRATEGIES:
                continue
            spec = strategies.STRATEGIES[base]
            payload = _status_row(base, spec, row, ledger, tape)
            payload["id"] = name
            payload["name"] = f"{spec['name']} · challenger {name.split('#', 1)[1]}"
            out.append(payload)
    finally:
        session.close()
    return {"strategies": out}


def _status_row(key: str, spec: dict, row, ledger: dict, tape: dict) -> dict:
    """One rule's row: the review's verdict, the tune, the tape and the bankroll."""
    tuned: dict = {}
    if row is not None and row.params_json:
        try:
            loaded = json.loads(row.params_json)
            if isinstance(loaded, dict):
                tuned = loaded
        except ValueError:
            tuned = {}
    return {
        **_strategy_payload(key, spec),
        "enabled": bool(row.enabled) if row is not None else True,
        "reviewed": row is not None,
        "last_score": row.last_score if row is not None else None,
        "consecutive_failures": (row.consecutive_failures or 0) if row is not None else 0,
        "note": (row.note or "") if row is not None else "",
        # From the trial ledger, not StrategyState: how many real-bar verdicts
        # were ever recorded and the best of them.
        "attempts": ledger.get(key, {}).get("attempts", 0),
        "best_deflated_sharpe": ledger.get(key, {}).get("best_deflated_sharpe"),
        "last_trial_at": ledger.get(key, {}).get("last_trial_at"),
        "tuned_params": tuned,
        "active_params": {**spec["default_params"], **tuned},
        "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
        "live_record": tape.get(key),
        # The bankroll in R (`services/stake`): what the rule has left to stake,
        # how many sessions it has gone with a shot and no winner, and whether it
        # is dead — off, with only a weekly walk-forward able to revive it.
        "stake_r": row.stake_r if row is not None else None,
        "dry_sessions": int(row.dry_sessions or 0) if row is not None else 0,
        "dead": stake.is_dead(row) if row is not None else False,
        "parent": row.parent if row is not None else None,
    }


@router.get("/strategies/live")
def strategies_live() -> dict:
    """The live record per strategy: closed round trips, realised R, and exits."""
    from ...services import live_edge

    return live_edge.scorecard()


@router.get("/strategies/history")
def strategies_history(
    strategy: str | None = Query(None, description="restrict to one strategy id"),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    """The trial ledger, newest first: every recorded gate verdict with its reasons."""
    return {"trials": trials.history(strategy, limit)}


@router.post("/run")
def run(req: BacktestRequest) -> dict:
    try:
        return service.run_backtest(req.strategy, req.params, req.symbol, req.days)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except qlib_model_service.NoPredictions as exc:
        # A missing signal is an input the screen can supply, not a bad request:
        # 422 with the one instruction that fixes it (refit on the Model tab).
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/optimize")
def optimize(req: OptimizationRequest) -> dict:
    try:
        return service.run_optimization(req.strategy, req.symbol, req.days)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except qlib_model_service.NoPredictions as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/vol-surface", response_model=VolSurfaceResponse)
def vol_surface(symbol: str = Query("SPY"), days: int = Query(504)) -> dict:
    ohlcv, _, source = service._data(symbol, days)  # noqa: SLF001 - internal access is fine here
    return {
        "symbol": symbol,
        "source": source,
        **vs.vol_surface(ohlcv["close"].to_numpy()),
    }


@router.get("/qlib")
def qlib_model() -> dict:
    """The last qlib model result, or why there is none. Never trains on a GET."""
    return qlib_model_service.status()


@router.post("/qlib/run")
def qlib_model_run() -> dict:
    """Train the model now. Minutes, synchronous, touches no order.

    503 when qlib is not installed (the detail carries the install command), 422
    when too few names carry enough real bars to rank a cross-section.
    """
    try:
        qlib_model_service.run()
    except qlib_model_service.QlibUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except qlib_model_service.PanelTooThin as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return qlib_model_service.status()