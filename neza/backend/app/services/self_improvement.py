"""Nightly / weekly self-improvement jobs.

Nightly: re-score each registered strategy on its OWN universe and disable any
that underperforms for N consecutive nights. The verdict is the gate's — a
strategy is healthy while it clears the backtest gate on at least one symbol it
could actually be asked to trade, scored one symbol at a time the way
`StrategyAgent.propose` scores it — with one veto from the other side: when the
trades the rule actually took have stopped paying (`live_edge`), the night
counts as a failure even if history still approves it. Weekly: a deterministic
walk-forward search — expand the grid, choose the best parameterisation on the
first 70% of the history, then gate that one choice on the untouched last 30%
with the full trial count charged to the deflation penalty. Accepted parameters
are persisted so the strategy agent proposes what actually passed, not the
hardcoded default.

Neither job scores a strategy on synthetic prices: `real_close_series` returns
None when real bars are unavailable and the strategy is skipped, not failed.

Every nightly verdict is also appended to the trial ledger (`backtest.trials`)
so the score and rejection reasons survive: `StrategyState` only holds the
latest row and overwrites it tomorrow.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from ..db import get_session
from ..db.models import StrategyState
from ..services import live_edge, universe
from ..services.backtest import strategies as registry
from ..services.backtest import trials
from ..services.backtest.gate import BacktestGate

logger = logging.getLogger(__name__)

UNDERPERFORM_DAYS = 5
IN_SAMPLE_FRACTION = 0.7
MIN_BARS = 120


def _state(session, name: str) -> StrategyState:
    state = session.get(StrategyState, name)
    if state is None:
        state = StrategyState(name=name, enabled=1, consecutive_failures=0, last_score=None, note="", updated_at=datetime.now(timezone.utc))
        session.add(state)
    state.updated_at = datetime.now(timezone.utc)
    return state


def _review_symbols(spec: dict) -> list[str]:
    """The symbols a strategy is scored on: its own asset class, never the other's.

    The whole tradeable sample of that class, not four fixed names: the strategy
    agent gates each candidate on its own history at propose time, and a review
    that averaged four unrelated symbols could not see a rule passing on GLD —
    so the review disabled the very rules the loop wanted to trade.
    """
    asset_class = spec.get("asset_class", "equity")
    if asset_class == "crypto":
        return [symbol for symbol, _ in universe.CRYPTO_UNIVERSE]
    # "any" is scored on the equity sample: a crypto series has ~5x the
    # volatility, so averaging the two scores would measure neither.
    return [symbol for symbol, _ in universe.TRADABLE if "/" not in symbol]


def _panel_closes(strategy_id: str) -> dict:
    if strategy_id == "pairs_statarb":
        symbols = sorted({s for pair in registry.PAIRS for s in pair if "/" not in s})
    else:
        symbols = [symbol for symbol, _ in universe.UNIVERSE]
    closes = {}
    for symbol in symbols:
        close = universe.real_close_series(symbol)
        if close is not None and len(close) >= MIN_BARS:
            closes[symbol] = close
    return closes


def _panel_scope(spec: dict) -> str:
    """Ledger scope for a panel strategy — the same basket label the sweep uses."""
    return "basket:CRYPTO" if spec.get("asset_class") == "crypto" else "basket:UNIVERSE"


def _real_benchmark():
    close = universe.real_close_series("SPY")
    if close is not None:
        return close
    return universe.benchmark_close()


def _skipped(strategy_id: str, session, reason: str) -> dict:
    """No real data: leave the state untouched rather than count a failure."""
    row = session.get(StrategyState, strategy_id)
    return {
        "strategy": strategy_id,
        "score": None,
        "enabled": bool(row.enabled) if row is not None else True,
        "failures": row.consecutive_failures if row is not None else 0,
        "skipped": reason,
    }


def _effective_params(session, strategy_id: str, spec: dict) -> tuple[dict, str]:
    """The parameters the nightly review scores, and where they came from.

    The weekly walk-forward persists accepted candidates to `params_json`; the
    nightly kill-switch used to score the spec defaults regardless, so an
    approved tune was never what the health check judged — it kept failing on
    the defaults and the strategy it improved stayed switched off. Score the
    same parameters the strategy agent would actually trade.
    """
    tuned: dict = {}
    row = session.get(StrategyState, strategy_id)
    if row is not None and row.params_json:
        try:
            loaded = json.loads(row.params_json)
            if isinstance(loaded, dict):
                tuned = loaded
        except ValueError:
            tuned = {}
    return {**spec["default_params"], **tuned}, ("tuned" if tuned else "default")


def nightly_review() -> dict:
    session = get_session()
    gate = BacktestGate()
    benchmark = _real_benchmark()
    # What each rule actually realised, from the trade log. A rule can pass on
    # years of history and still be losing on every trade it takes now, and
    # until this the loop had no way of hearing that: the review only ever
    # asked the backtest. A log that cannot be read costs the veto, not the
    # review — that is the behaviour the loop had before the tape existed.
    try:
        live = live_edge.scorecard()["strategies"]
    except Exception:  # noqa: BLE001 — the tape is a veto, not a dependency
        logger.warning("could not replay the live record", exc_info=True)
        live = {}

    report = []
    for strategy_id, spec in registry.STRATEGIES.items():
        if strategy_id == "buy_hold":
            continue

        if spec.get("panel"):
            closes = _panel_closes(strategy_id)
            if len(closes) < 2:
                report.append(_skipped(strategy_id, session, "no real price history for the basket"))
                continue
            params, params_label = _effective_params(session, strategy_id, spec)
            result = gate.evaluate_panel(
                strategy_id, params, closes, benchmark, n_candidates=1
            )
            trials.record(
                strategy_id,
                params,
                result,
                scope=_panel_scope(spec),
                index=max((c.index for c in closes.values()), key=len),
                origin="nightly",
                session=session,
            )
            avg = result.deflated_sharpe
            basis = f"{len(closes)}-symbol basket"
            passed = 1 if result.passed else 0
            tried = 1
        else:
            scores = []
            passed = 0
            params, params_label = _effective_params(session, strategy_id, spec)
            for symbol in _review_symbols(spec):
                close = universe.real_close_series(symbol)
                if close is None or len(close) < MIN_BARS:
                    continue
                result = gate.evaluate(
                    strategy_id,
                    params,
                    close,
                    benchmark,
                    n_candidates=1,
                    symbol=symbol,
                )
                trials.record(
                    strategy_id,
                    params,
                    result,
                    scope=symbol,
                    index=close.index,
                    origin="nightly",
                    session=session,
                )
                scores.append(result.deflated_sharpe)
                passed += 1 if result.passed else 0
            if not scores:
                report.append(_skipped(strategy_id, session, "no real price history"))
                continue
            avg = sum(scores) / len(scores)
            basis = f"{len(scores)} symbols"
            tried = len(scores)

        state = _state(session, strategy_id)
        record = live.get(strategy_id)
        # The gate is the arbiter of the backtest, and it approves one candidate
        # at a time: a strategy is healthy tonight when it clears the gate on at
        # least one symbol it could actually be asked to trade. Comparing a
        # four-symbol average against a different number (0.5) than the gate
        # itself applies (its deflated-Sharpe bar) disabled rules that the gate
        # was approving symbol by symbol — the loop's proposals were dropped
        # before Decision ever saw them, and the switch could never come back on.
        #
        # The tape gets a veto of its own, on the same terms: a night is a
        # failure when the gate rejects the rule OR when the trades it actually
        # took say it has stopped paying (see `live_edge`). History can be
        # right and the market wrong about it; after five such nights the rule
        # is switched off, exactly as one that never passed the gate was.
        if passed and not live_edge.disagrees(record):
            state.consecutive_failures = 0
            state.enabled = 1
        else:
            state.consecutive_failures = (state.consecutive_failures or 0) + 1
            if state.consecutive_failures >= UNDERPERFORM_DAYS:
                state.enabled = 0
        state.last_score = round(avg, 4)
        params_note = " · scored tuned params" if params_label == "tuned" else ""
        live_note = live_edge.note(record)
        state.note = (
            f"avg deflated Sharpe {avg:.3f} over {basis}; gate passed {passed}/{tried}{params_note}"
            + (f" · {live_note}" if live_note else "")
        )
        report.append({
            "strategy": strategy_id,
            "score": round(avg, 3),
            "passed": passed,
            "of": tried,
            "enabled": bool(state.enabled),
            "failures": state.consecutive_failures,
            "basis": basis,
            # None until the rule has closed a trade: no record is not a pass.
            "live_record": (
                {
                    "round_trips": record["round_trips"],
                    "avg_r": record["avg_r"],
                    "verdict": record["verdict"],
                }
                if live_note
                else None
            ),
        })

    session.commit()
    session.close()
    return {"ts": datetime.now(timezone.utc).isoformat(), "reviewed": report}


def weekly_proposals() -> dict:
    session = get_session()
    gate = BacktestGate()
    benchmark = _real_benchmark()

    proposals: list[dict] = []
    for strategy_id, spec in registry.STRATEGIES.items():
        grid = spec.get("grid") or {}
        if not grid:
            continue
        _, combos = registry.expand_grid(grid)
        if spec.get("panel"):
            closes = _panel_closes(strategy_id)
            if len(closes) < 2:
                proposals.append({"strategy": strategy_id, "accepted": False, "params": None,
                                  "trials": len(combos), "reasons": ["no real price history for the basket"]})
                continue
            record = _walk_forward_panel(strategy_id, combos, closes, benchmark, gate)
        else:
            closes = _class_closes(spec)
            if len(closes) < 3:
                proposals.append({
                    "strategy": strategy_id,
                    "accepted": False,
                    "params": None,
                    "trials": len(combos),
                    "reasons": ["no real price history for the asset class"],
                })
                continue
            record = _walk_forward_class(strategy_id, combos, closes, benchmark, gate)
        proposals.append(record)

        if record["accepted"]:
            state = _state(session, strategy_id)
            state.params_json = json.dumps(record["params"], sort_keys=True)
            state.note = (
                f"walk-forward accepted ({record['trials']} trials, "
                f"held-out deflated Sharpe {record['deflated_sharpe']})"
            )

    session.commit()
    session.close()

    accepted = [p for p in proposals if p["accepted"]]
    note = f"{len(accepted)}/{len(proposals)} strategies accepted a walk-forward candidate"
    return {"ts": datetime.now(timezone.utc).isoformat(), "note": note, "proposals": proposals}


def _class_closes(spec: dict) -> dict:
    """Real closes for every symbol of the strategy's asset class."""
    closes = {}
    for symbol in _review_symbols(spec):
        close = universe.real_close_series(symbol)
        if close is not None and len(close) >= MIN_BARS:
            closes[symbol] = close
    return closes


def _walk_forward_class(strategy_id, combos, closes, benchmark, gate) -> dict:
    """Walk-forward over the whole asset class, pooled cross-sectionally.

    The old version tuned on ONE symbol (AAPL): a single name's held-out tail
    is a coin flip, so every held-out Sharpe came back negative and the weekly
    job could never accept anything. The class pool is the book the accepted
    params will actually be traded on, and its diversified returns give the
    held-out test a real signal to read. One cutoff date for the whole class so
    no symbol leaks the held-out period; the full trial count is charged to the
    held-out verdict, the same deflation as everywhere else.
    """
    index = max((c.index for c in closes.values()), key=len)
    cutoff = index[int(len(index) * IN_SAMPLE_FRACTION)]
    train = {s: c[c.index <= cutoff] for s, c in closes.items()}
    test = {s: c[c.index > cutoff] for s, c in closes.items()}

    best_params, best_score = None, float("-inf")
    for params in combos:
        result = gate.evaluate_class(strategy_id, params, train, benchmark, n_candidates=1)
        if result.deflated_sharpe > best_score:
            best_score, best_params = result.deflated_sharpe, params

    held_out = gate.evaluate_class(strategy_id, best_params, test, benchmark, n_candidates=len(combos))
    return {
        "strategy": strategy_id,
        "class_size": len(closes),
        "trials": len(combos),
        "params": best_params,
        "in_sample_deflated_sharpe": round(best_score, 3),
        "accepted": held_out.passed,
        "deflated_sharpe": held_out.deflated_sharpe,
        "dsr": held_out.dsr,
        "reasons": held_out.reasons,
    }


def _walk_forward_panel(strategy_id, combos, closes, benchmark, gate) -> dict:
    # One cutoff date for the whole basket so no leg leaks the held-out period.
    index = max((c.index for c in closes.values()), key=len)
    cutoff = index[int(len(index) * IN_SAMPLE_FRACTION)]
    train = {s: c[c.index <= cutoff] for s, c in closes.items()}
    test = {s: c[c.index > cutoff] for s, c in closes.items()}
    best_params, best_score = None, float("-inf")
    for params in combos:
        result = gate.evaluate_panel(strategy_id, params, train, benchmark, n_candidates=1)
        if result.deflated_sharpe > best_score:
            best_score, best_params = result.deflated_sharpe, params
    held_out = gate.evaluate_panel(strategy_id, best_params, test, benchmark, n_candidates=len(combos))
    return {
        "strategy": strategy_id,
        "basket": sorted(closes),
        "trials": len(combos),
        "params": best_params,
        "in_sample_deflated_sharpe": round(best_score, 3),
        "accepted": held_out.passed,
        "deflated_sharpe": held_out.deflated_sharpe,
        "dsr": held_out.dsr,
        "reasons": held_out.reasons,
    }