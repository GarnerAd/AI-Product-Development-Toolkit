"""Unit tests for self-improvement + the IBKR adapter."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from app.brokers.base import BrokerUnavailable
from app.brokers.ibkr import IbkrBroker
from app.config import get_settings
from app.db import get_session, init_db
from app.db.models import StrategyState
from app.schemas.agent import Order, Side
from app.services import self_improvement as si
from app.services.backtest import strategies as registry
from app.services.backtest.gate import GateResult
from app.services.self_improvement import nightly_review, weekly_proposals


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def _series(n: int = 400) -> pd.Series:
    index = pd.bdate_range("2024-01-02", periods=n)
    return pd.Series([100.0 + 0.05 * i for i in range(n)], index=index)


def _patch_real_data(monkeypatch: pytest.MonkeyPatch, series: pd.Series | None = None) -> None:
    from app.services import universe

    payload = series if series is not None else _series()
    monkeypatch.setattr(universe, "real_close_series", lambda key: payload)


def _result(score: float, passed: bool) -> GateResult:
    return GateResult(
        passed=passed,
        sharpe=score,
        deflated_sharpe=score,
        dsr=0.99 if passed else 0.1,
        max_drawdown=-0.02,
        trades=10,
        oos_sharpe=score,
        reasons=[] if passed else ["stubbed failure"],
    )


def _patch_gate(monkeypatch: pytest.MonkeyPatch, score: float = 0.0, accept_held_out: bool = False,
                by_params: bool = False, pass_single: bool = True, pass_only: str | None = None):
    """Gate stub. Candidates score `score`, or 1 + max(numeric param)/1000 when
    `by_params`, so the walk-forward picks the largest lookback/window. The
    held-out run scores 1.0 and passes only when `accept_held_out`; a
    single-symbol run passes unless `pass_only` names the one symbol it approves."""
    calls: list[dict] = []

    def _score(params: dict) -> float:
        if not by_params:
            return score
        numeric = [float(v) for v in params.values() if isinstance(v, (int, float))]
        return 1.0 + max(numeric) / 1000.0

    def _verdict(n_candidates: int, symbol: str | None) -> bool:
        if n_candidates > 1:
            return accept_held_out
        if pass_only is not None:
            return symbol == pass_only
        return pass_single

    class StubGate:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def evaluate(self, strategy_id, params, close, benchmark, n_candidates=1, *, symbol=None, source="real"):
            calls.append({"strategy": strategy_id, "params": params, "n": n_candidates,
                          "symbol": symbol, "bars": len(close), "panel": False})
            held_out = n_candidates > 1
            return _result(_score(params) if not held_out else 1.0, _verdict(n_candidates, symbol))

        def evaluate_panel(self, strategy_id, params, closes, benchmark, n_candidates=1, *, source="real"):
            calls.append({"strategy": strategy_id, "params": params, "n": n_candidates,
                          "symbol": None, "bars": len(next(iter(closes.values()))), "panel": True})
            held_out = n_candidates > 1
            return _result(_score(params) if not held_out else 1.0, _verdict(n_candidates, None))

        def evaluate_class(self, strategy_id, params, closes, benchmark, n_candidates=1, *, source="real"):
            calls.append({"strategy": strategy_id, "params": params, "n": n_candidates,
                          "symbol": None, "bars": len(next(iter(closes.values()))),
                          "panel": False, "class": True})
            held_out = n_candidates > 1
            return _result(_score(params) if not held_out else 1.0, _verdict(n_candidates, None))

    monkeypatch.setattr(si, "BacktestGate", StubGate)
    return calls


def test_nightly_review_skips_rather_than_scoring_synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    """No real bars = skipped, not failed, and no state is invented from noise."""
    from app.services import universe

    monkeypatch.setattr(universe, "real_close_series", lambda key: None)
    report = nightly_review()

    assert len(report["reviewed"]) >= 8
    assert all("strategy" in r and "enabled" in r for r in report["reviewed"])
    assert all(r["score"] is None and "skipped" in r for r in report["reviewed"])

    session = get_session()
    count = session.query(StrategyState).count()
    session.close()
    assert count == 0


def test_nightly_review_disables_after_consecutive_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing clears the gate for five nights: the rule is switched off."""
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.1, pass_single=False)

    for _ in range(si.UNDERPERFORM_DAYS):
        report = nightly_review()

    assert all(r["score"] is not None for r in report["reviewed"])
    assert all(r["passed"] == 0 for r in report["reviewed"])
    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    assert state.consecutive_failures == si.UNDERPERFORM_DAYS
    assert state.enabled == 0
    session.close()


def test_nightly_review_follows_the_gate_not_the_average(monkeypatch: pytest.MonkeyPatch) -> None:
    """One symbol the gate approves keeps the rule on, however low the average.

    The strategy agent gates each candidate on its own history; a rule that the
    gate approves on GLD is tradable even when the mean deflated Sharpe over
    forty symbols is 0.1. Disabling it on that mean was the deadlock.
    """
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.1, pass_only="GLD")

    report = nightly_review()

    momentum = next(r for r in report["reviewed"] if r["strategy"] == "momentum_n")
    assert momentum["passed"] == 1
    assert momentum["of"] > 1
    assert momentum["score"] == pytest.approx(0.1)
    assert momentum["enabled"] is True
    assert momentum["failures"] == 0


def test_nightly_review_re_enables_a_rule_the_gate_approves_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule switched off by an idle stretch comes back once the gate approves it."""
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.1, pass_single=False)
    for _ in range(si.UNDERPERFORM_DAYS):
        nightly_review()
    session = get_session()
    assert session.get(StrategyState, "momentum_n").enabled == 0
    session.close()

    _patch_gate(monkeypatch, score=0.1, pass_only="GLD")
    nightly_review()

    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    assert state.enabled == 1
    assert state.consecutive_failures == 0
    session.close()


def test_nightly_review_scores_the_accepted_tune_not_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """A persisted walk-forward tune is what the kill-switch judges.

    The weekly loop accepted `{lookback: 21}` and stored it in params_json; the
    nightly review must score those parameters, not the spec default of 90 —
    otherwise the approved tune never influences whether the strategy stays on.
    """
    _patch_real_data(monkeypatch)
    session = get_session()
    session.add(
        StrategyState(
            name="momentum_n",
            enabled=0,
            consecutive_failures=1,
            last_score=0.1,
            note="",
            params_json=json.dumps({"lookback": 21}),
        )
    )
    session.commit()
    session.close()

    calls = _patch_gate(monkeypatch, score=0.9)

    report = nightly_review()

    momentum = [c for c in calls if c["strategy"] == "momentum_n" and not c["panel"]]
    assert momentum, "momentum_n must be scored"
    assert {c["params"]["lookback"] for c in momentum} == {21}

    row = next(r for r in report["reviewed"] if r["strategy"] == "momentum_n")
    assert row["enabled"] is True  # the tune clears the gate, so it comes back on

    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    assert "scored tuned params" in state.note
    assert state.params_json is not None  # the tune survives the review
    session.close()


def test_nightly_review_scores_defaults_when_no_tune_is_persisted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an accepted tune the review keeps scoring the spec defaults."""
    _patch_real_data(monkeypatch)
    calls = _patch_gate(monkeypatch, score=0.9)

    nightly_review()

    momentum = [c for c in calls if c["strategy"] == "momentum_n" and not c["panel"]]
    assert momentum
    assert {c["params"]["lookback"] for c in momentum} == {90}

    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    assert "scored tuned params" not in state.note
    session.close()


def test_review_samples_the_whole_tradeable_class() -> None:
    """The nightly review looks at every name the strategy agent could be asked
    to trade — including the macro proxy ETFs — and never crosses asset classes."""
    from app.services import universe

    equity = si._review_symbols(registry.STRATEGIES["momentum_n"])
    crypto = si._review_symbols(registry.STRATEGIES["breakout"])

    assert {"AAPL", "SPY", "GLD", "UUP", "EWJ"} <= set(equity)
    assert {symbol for symbol, _ in universe.UNIVERSE} <= set(equity)
    assert not any("/" in symbol for symbol in equity)
    assert {"BTC/USD", "ADA/USD", "DOGE/USD", "AVAX/USD"} <= set(crypto)
    assert all("/" in symbol for symbol in crypto)
    # "any" strategies are scored on the equity sample, not a blend of both.
    assert si._review_symbols(registry.STRATEGIES["tsmom_vol_target"]) == equity


def test_nightly_review_scores_each_strategy_on_its_own_universe(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_real_data(monkeypatch)
    calls = _patch_gate(monkeypatch, score=0.9)

    nightly_review()
    single = [c for c in calls if not c["panel"]]
    breakout = {c["symbol"] for c in single if c["strategy"] == "breakout"}
    momentum = {c["symbol"] for c in single if c["strategy"] == "momentum_n"}
    assert breakout and all("/" in s for s in breakout)  # crypto strategy on crypto bars
    assert momentum and all("/" not in s for s in momentum)  # equity strategy on equities
    assert any(c["panel"] for c in calls)  # panel strategies are scored as a basket


def test_weekly_walk_forward_gates_only_the_held_out_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    series = _series(400)
    _patch_real_data(monkeypatch, series)
    calls = _patch_gate(monkeypatch, accept_held_out=True, by_params=True)

    result = weekly_proposals()

    # A research rule is not swept: its signal is a file a person refreshes, so
    # the loop would only be tuning over someone else's fit.
    gated = [
        s for s, spec in registry.STRATEGIES.items()
        if spec.get("grid") and not spec.get("research")
    ]
    assert len(result["proposals"]) == len(gated)
    assert all("accepted" in p for p in result["proposals"])

    momentum = next(p for p in result["proposals"] if p["strategy"] == "momentum_n")
    trials = len(registry.STRATEGIES["momentum_n"]["grid"]["lookback"])
    assert momentum["trials"] == trials
    assert momentum["params"] == {"lookback": 252}  # best in-sample deflated Sharpe
    assert momentum["accepted"] is True

    single = [c for c in calls if c["strategy"] == "momentum_n" and not c["panel"]]
    assert len(single) == trials + 1  # every combo in-sample, then one held-out run
    assert single[-1]["n"] == trials  # the full trial count is charged to the deflation bar
    assert all(c["class"] for c in single)  # scored on the pooled asset class, not one symbol
    # One cutoff date for the whole class: the tail is everything after the
    # 70% date, and the in-sample window includes the cutoff date itself.
    test_bars = len(series) - (int(len(series) * si.IN_SAMPLE_FRACTION) + 1)
    assert single[-1]["bars"] == test_bars
    assert all(c["bars"] == len(series) - test_bars for c in single[:-1])


def test_weekly_acceptance_persists_the_tuned_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, accept_held_out=True, by_params=True)

    weekly_proposals()

    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    session.close()
    assert state is not None and state.params_json is not None
    assert json.loads(state.params_json) == {"lookback": 252}


def test_weekly_rejection_persists_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, accept_held_out=False)

    result = weekly_proposals()

    assert not any(p["accepted"] for p in result["proposals"])
    session = get_session()
    state = session.get(StrategyState, "momentum_n")
    session.close()
    assert state is None or state.params_json is None


def test_ibkr_unavailable_without_gateway() -> None:
    broker = IbkrBroker(get_settings())
    assert broker.is_available() is False
    with pytest.raises(BrokerUnavailable):
        broker.place_order(Order(symbol="AAPL", side=Side.BUY, quantity=10))


def _patch_live(monkeypatch: pytest.MonkeyPatch, records: dict[str, dict]) -> None:
    """Stand in for the trade log: the review reads these realised records."""
    monkeypatch.setattr(
        si.live_edge, "scorecard", lambda *args, **kwargs: {"strategies": records}
    )


def _live_record(n: int, r: float, verdict: str) -> dict:
    return {"round_trips": n, "avg_r": r, "se_r": 0.0, "verdict": verdict}


def test_nightly_review_counts_a_losing_live_record_as_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate approves a rule the tape says has stopped paying: that night fails.

    The backtest is scored on years of history; the tape is the money the rule
    actually made. When the second contradicts the first the night counts as a
    failure, so the rule is switched off the way a rule that never passed the
    gate was, instead of being re-scored healthy forever.
    """
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.5)  # every symbol clears the gate
    _patch_live(monkeypatch, {"breakout": _live_record(24, -0.9, "tape disagrees")})

    report = nightly_review()

    breakout = next(r for r in report["reviewed"] if r["strategy"] == "breakout")
    quiet = next(r for r in report["reviewed"] if r["strategy"] == "momentum_n")
    assert breakout["passed"] >= 1
    assert breakout["failures"] == 1
    assert breakout["live_record"] == {
        "round_trips": 24,
        "avg_r": -0.9,
        "verdict": "tape disagrees",
    }
    # A rule with no closed trades is not guilty by association.
    assert quiet["live_record"] is None
    assert quiet["failures"] == 0

    session = get_session()
    state = session.get(StrategyState, "breakout")
    session.close()
    assert state.note.endswith("live: 24 round trips, mean -0.90R±0.00 — tape disagrees")


def test_nightly_review_switches_off_a_rule_the_tape_keeps_refusing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five nights of a negative live record, and the gate is overruled."""
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.5)
    _patch_live(monkeypatch, {"breakout": _live_record(24, -0.9, "tape disagrees")})

    for _ in range(si.UNDERPERFORM_DAYS):
        nightly_review()

    session = get_session()
    state = session.get(StrategyState, "breakout")
    session.close()
    assert state.consecutive_failures == si.UNDERPERFORM_DAYS
    assert state.enabled == 0


def test_nightly_review_leaves_a_rule_the_tape_agrees_with_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A live record that clears its error bar is not a reason to touch the switch."""
    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.5)
    _patch_live(monkeypatch, {"breakout": _live_record(24, 0.4, "tape agrees")})

    report = nightly_review()

    breakout = next(r for r in report["reviewed"] if r["strategy"] == "breakout")
    assert breakout["failures"] == 0
    assert breakout["enabled"] is True
    assert breakout["live_record"]["verdict"] == "tape agrees"


def _row(name: str) -> StrategyState | None:
    session = get_session()
    state = session.get(StrategyState, name)
    session.close()
    return state


def test_nightly_review_keeps_a_broke_rule_off_though_the_gate_approves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """History can still approve a rule that has spent its bankroll; the money cannot.

    The nightly review used to switch a rule back on the moment the gate passed,
    so a book of rules that had each lost their stake came back every night. A
    bankrolled rule has to be revived by the weekly walk-forward instead, on bars
    it never saw.
    """
    from datetime import datetime, timezone

    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, score=0.5)
    _patch_live(monkeypatch, {})
    nightly_review()  # the review's rows exist
    nightly_review()  # and their bankrolls are settled

    session = get_session()
    state = session.get(StrategyState, "breakout")
    state.stake_r = 0.0
    state.died_at = datetime.now(timezone.utc)
    session.commit()
    session.close()

    report = nightly_review()

    breakout = next(r for r in report["reviewed"] if r["strategy"] == "breakout")
    assert breakout["passed"] >= 1  # history still approves it
    assert breakout["enabled"] is False  # the bankroll does not
    assert breakout["dead"] is True
    assert "dead" in _row("breakout").note


def test_a_doubled_bankroll_buys_a_challenger_from_the_weekly_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The only way a new rule enters the world: a rich rule paying for it."""
    from app.services import stake

    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, by_params=True, accept_held_out=True)
    session = get_session()
    session.add(
        StrategyState(
            name="breakout",
            enabled=1,
            stake_r=stake.SPAWN_STAKE_R,
            dry_sessions=0,
            consecutive_failures=0,
        )
    )
    session.commit()
    session.close()

    result = weekly_proposals()

    breakout = next(p for p in result["proposals"] if p["strategy"] == "breakout")
    funded = breakout["funded_challenger"]
    child = _row("breakout#2")
    assert funded["strategy"] == "breakout#2"
    assert child.parent == "breakout"
    assert child.stake_r == stake.SPAWN_COST_R
    # The challenger trades the parameterisation the search scored second best,
    # not the parent's own, and the parent paid for it out of its bankroll.
    assert child.params_json is not None
    assert child.params_json != _row("breakout").params_json
    assert _row("breakout").stake_r == pytest.approx(stake.SPAWN_STAKE_R - stake.SPAWN_COST_R)


def test_the_weekly_job_revives_a_dead_rule_that_passes_on_unseen_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timezone

    from app.services import stake

    _patch_real_data(monkeypatch)
    _patch_gate(monkeypatch, by_params=True, accept_held_out=True)
    session = get_session()
    session.add(
        StrategyState(
            name="breakout",
            enabled=0,
            stake_r=0.0,
            dry_sessions=stake.PATIENCE_SESSIONS,
            died_at=datetime.now(timezone.utc),
        )
    )
    session.commit()
    session.close()

    weekly_proposals()

    row = _row("breakout")
    assert row.enabled == 1
    assert row.stake_r == stake.REVIVE_R  # half a bankroll, not a clean slate
    assert row.died_at is None
    assert "revived" in row.note
