"""The strategy trial ledger: every gate verdict, remembered.

`StrategyState` keeps only the latest verdict per strategy and overwrites it
every night, so a strategy that fails for months leaves no record of what was
already tried or why it died. Each row here is one gate evaluation — strategy,
parameterisation, scope, last bar date, score and the literal rejection reasons
— so the next review, sweep or proposal starts from what is already known.

`BacktestGate` stays pure and deterministic: recording happens at the callers
(`self_improvement.nightly_review`, `scripts/strategy_sweep.py --record`)
through `record`, never inside the gate, so existing tests that construct the
gate directly are unaffected.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from ...db import get_session
from ...db.models import StrategyTrial
from .gate import GateResult


def params_hash(params: dict) -> str:
    """Short stable hash of a parameterisation, independent of key order."""
    canonical = json.dumps(params, sort_keys=True, default=str)
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]


def data_end(index) -> str | None:
    """ISO date of the last bar in the series, or None if there is no series."""
    if index is None:
        return None
    try:
        return index[-1].date().isoformat()
    except (IndexError, AttributeError, TypeError):
        return None


def _row(trial: StrategyTrial) -> dict:
    return {
        "id": trial.id,
        "ts": trial.ts.isoformat() if trial.ts else None,
        "strategy_id": trial.strategy_id,
        "params": json.loads(trial.params_json) if trial.params_json else {},
        "params_hash": trial.params_hash,
        "scope": trial.scope,
        "n_bars": trial.n_bars,
        "data_end": trial.data_end,
        "passed": bool(trial.passed),
        "sharpe": trial.sharpe,
        "deflated_sharpe": trial.deflated_sharpe,
        "dsr": trial.dsr,
        "max_drawdown": trial.max_drawdown,
        "trades": trial.trades,
        "oos_sharpe": trial.oos_sharpe,
        "source": trial.source,
        "n_candidates": trial.n_candidates,
        "origin": trial.origin,
        "reasons": json.loads(trial.reasons_json) if trial.reasons_json else [],
    }


def record(
    strategy_id: str,
    params: dict,
    result: GateResult,
    *,
    scope: str,
    index=None,
    n_candidates: int = 1,
    origin: str = "nightly",
    session=None,
) -> StrategyTrial:
    """Append one gate verdict to the ledger.

    `index` is the bar index the gate ran on (a Series' index, or the panel's
    shared index) so the row knows how much history it judged and on what day
    it ended. Pass `session` to join an existing transaction (the caller then
    commits); otherwise a session is opened and committed here.
    """
    own_session = session is None
    if own_session:
        session = get_session()
    try:
        trial = StrategyTrial(
            ts=datetime.now(timezone.utc),
            strategy_id=strategy_id,
            params_hash=params_hash(params),
            params_json=json.dumps(params, sort_keys=True, default=str),
            scope=scope,
            n_bars=len(index) if index is not None else 0,
            data_end=data_end(index),
            passed=int(bool(result.passed)),
            sharpe=result.sharpe,
            deflated_sharpe=result.deflated_sharpe,
            dsr=result.dsr,
            max_drawdown=result.max_drawdown,
            trades=result.trades,
            oos_sharpe=result.oos_sharpe,
            source=result.source,
            n_candidates=n_candidates,
            origin=origin,
            reasons_json=json.dumps(list(result.reasons)),
        )
        session.add(trial)
        # Sessions are opened with autoflush=False, so flush explicitly: a
        # `seen()` call later in the same transaction must find this row.
        session.flush()
        if own_session:
            session.commit()
        return trial
    finally:
        if own_session:
            session.close()



def seen(strategy_id: str, params: dict, scope: str, end: str | None, session=None):
    """The newest trial for this exact (strategy, params, scope, data_end), or None.

    Identity is the 4-tuple: same params judged on a newer bar is a new trial,
    not a repeat. Used to keep a re-run of the sweep from filing duplicates.
    """
    own_session = session is None
    if own_session:
        session = get_session()
    try:
        return (
            session.query(StrategyTrial)
            .filter(
                StrategyTrial.strategy_id == strategy_id,
                StrategyTrial.params_hash == params_hash(params),
                StrategyTrial.scope == scope,
                StrategyTrial.data_end == end,
            )
            .order_by(StrategyTrial.id.desc())
            .first()
        )
    finally:
        if own_session:
            session.close()


def history(strategy_id: str | None = None, limit: int = 100) -> list[dict]:
    """Recorded trials, newest first."""
    session = get_session()
    try:
        query = session.query(StrategyTrial)
        if strategy_id:
            query = query.filter(StrategyTrial.strategy_id == strategy_id)
        rows = query.order_by(StrategyTrial.id.desc()).limit(limit).all()
        return [_row(r) for r in rows]
    finally:
        session.close()


def summary_by_strategy() -> dict[str, dict]:
    """Per-strategy ledger roll-up for the status endpoint (one query)."""
    from sqlalchemy import func

    session = get_session()
    try:
        rows = (
            session.query(
                StrategyTrial.strategy_id,
                func.count(StrategyTrial.id),
                func.max(StrategyTrial.deflated_sharpe),
                func.max(StrategyTrial.ts),
            )
            .filter(StrategyTrial.source == "real")
            .group_by(StrategyTrial.strategy_id)
            .all()
        )
        return {
            strategy_id: {
                "attempts": int(count),
                "best_deflated_sharpe": best,
                "last_trial_at": last.isoformat() if last else None,
            }
            for strategy_id, count, best, last in rows
        }
    finally:
        session.close()
