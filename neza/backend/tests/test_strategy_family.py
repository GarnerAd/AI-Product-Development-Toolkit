"""Routing tests for strategy-family selection."""
from __future__ import annotations

import numpy as np
import pytest

from app.agents.strategy import _FAMILIES, StrategyAgent
from app.schemas.agent import AnalystReport


def _report(trending: float = 0.9) -> AnalystReport:
    return AnalystReport(
        regime="test",
        risk_on=0.5,
        trending=trending,
        vol_level="moderate",
        sector_strength={},
        watchlist=[],
        rationale="test",
    )


def test_crypto_takes_its_own_family() -> None:
    """A 24/7 asset should not inherit an equity regime label."""
    returns = np.full(120, 0.01)

    assert StrategyAgent._family(_report(), returns, "BTC/USD") == "crypto"
    assert StrategyAgent._family(_report(), returns, "AAPL") == "trending"


def test_crypto_family_declares_exactly_one_candidate() -> None:
    """Each extra candidate raises the luck penalty the survivor must clear."""
    assert len(_FAMILIES["crypto"]) == 1
    strategy_id, params = _FAMILIES["crypto"][0]
    assert strategy_id == "breakout"
    assert params == {"lookback": 55}


@pytest.mark.parametrize("symbol", ["BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD"])
def test_every_crypto_pair_routes_to_the_crypto_family(symbol: str) -> None:
    assert StrategyAgent._family(_report(trending=0.0), np.zeros(120), symbol) == "crypto"


def test_a_volatile_instrument_takes_the_vol_targeted_rule() -> None:
    """~42% annualised vol: the size has to move with the tape, so the rule
    built to do that is the one that gets tested."""
    returns = np.random.default_rng(11).normal(0.0, 0.03, 200)

    assert StrategyAgent._family(_report(trending=0.1), returns, "META") == "high_vol"
    strategy_id, _ = _FAMILIES["high_vol"][0]
    assert strategy_id == "tsmom_vol_target"


def test_a_choppy_instrument_takes_the_pullback_rule() -> None:
    """No trend, no reversion, low vol: the dip-buying rule is tested."""
    returns = np.random.default_rng(5).normal(0.0, 0.008, 200)

    assert StrategyAgent._family(_report(trending=0.1), returns, "AAPL") == "default"
    strategy_id, _ = _FAMILIES["default"][0]
    assert strategy_id == "rsi2_trend_reversal"


def test_every_live_single_name_rule_owns_exactly_one_regime() -> None:
    """All five live single-name rules are reachable, each from one family."""
    from app.services.backtest import strategies as registry

    assert all(len(family) == 1 for family in _FAMILIES.values())
    picked = [family[0][0] for family in _FAMILIES.values()]
    assert len(picked) == len(set(picked))
    assert _FAMILIES["trending"][0][0] == "momentum_n"
    assert _FAMILIES["mean_reverting"][0][0] == "mean_reversion"
    live_single = {
        key
        for key, spec in registry.STRATEGIES.items()
        if spec.get("live") and not spec.get("panel")
    }
    assert set(picked) == live_single


# --- gate inputs: real data only, and the review's verdict is obeyed ---------


def _candidate(symbol: str = "AAPL"):
    from app.schemas.agent import WatchCandidate

    return WatchCandidate(symbol=symbol, sector="Technology", reason="test", score=1.0)


def _real_series(n: int = 300):
    import pandas as pd

    index = pd.bdate_range("2024-01-02", periods=n)
    return pd.Series([100.0 * 1.0005**i for i in range(n)], index=index)


def _passing_result(**kwargs):
    from app.services.backtest.gate import GateResult

    return GateResult(
        passed=True, sharpe=2.0, deflated_sharpe=1.5, dsr=0.99,
        max_drawdown=-0.05, trades=4, oos_sharpe=1.0, reasons=[],
        source=kwargs.get("source", "real"),
    )


def test_propose_refuses_without_real_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """A seeded random walk can pass a momentum gate by luck — never score it."""
    from app.services import universe

    monkeypatch.setattr(universe, "real_close_series", lambda key: None)
    proposal = StrategyAgent().propose(_report(), _candidate())

    assert proposal.backtest_passed is False
    assert "no real price history" in proposal.rationale


def test_disabled_strategy_is_skipped_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agents import strategy as strategy_module

    series = _real_series()
    monkeypatch.setattr(strategy_module.universe, "real_close_series", lambda key: series)
    monkeypatch.setattr(strategy_module.universe, "benchmark_close", lambda *a, **k: series)
    monkeypatch.setattr(StrategyAgent, "_state", staticmethod(lambda sid: (False, {})))

    proposal = StrategyAgent().propose(_report(), _candidate())

    assert proposal.backtest_passed is False
    assert "disabled by nightly review" in proposal.rationale


def test_tuned_params_replace_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agents import strategy as strategy_module

    series = _real_series()
    monkeypatch.setattr(strategy_module.universe, "real_close_series", lambda key: series)
    monkeypatch.setattr(strategy_module.universe, "benchmark_close", lambda *a, **k: series)
    monkeypatch.setattr(StrategyAgent, "_state", staticmethod(lambda sid: (True, {"lookback": 21})))

    seen: dict = {}

    class StubGate:
        def evaluate(self, strategy_id, params, close, benchmark, n_candidates=1, *, symbol=None, source="real"):
            seen.update(params=params, n=n_candidates, symbol=symbol, source=source)
            return _passing_result(source=source)

    proposal = StrategyAgent(gate=StubGate()).propose(_report(), _candidate())

    assert proposal.backtest_passed is True
    assert seen["params"]["lookback"] == 21  # measured, not hardcoded
    assert seen["source"] == "real"
    assert seen["symbol"] == "AAPL"
    assert seen["n"] == 1  # one candidate per family, so one trial charged


# --- funded challengers: a second rule in a family, paid for by the first ----


def test_a_funded_challenger_joins_its_parents_family() -> None:
    """`breakout#2` is a rule of the crypto family, and it is the same function."""
    from app.db import get_session, init_db
    from app.db.models import StrategyState
    from app.services.backtest import strategies as registry

    init_db("sqlite://")
    session = get_session()
    session.add(
        StrategyState(name="breakout#2", enabled=1, parent="breakout", stake_r=4.0, dry_sessions=0)
    )
    session.commit()
    session.close()

    members = StrategyAgent._members("crypto")

    assert [name for name, _ in members] == ["breakout", "breakout#2"]
    assert members[1][1] == registry.STRATEGIES["breakout"]["default_params"]
    assert registry.get_strategy("breakout#2") is registry.STRATEGIES["breakout"]
    # A family with no funded challenger is what it always was.
    assert len(StrategyAgent._members("default")) == 1


def test_the_better_funded_rule_is_asked_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The champion defends its place: the challenger is only gated if it fails."""
    from app.agents import strategy as strategy_module
    from app.db import get_session, init_db
    from app.db.models import StrategyState
    from app.services import stake

    init_db("sqlite://")
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=4.0, dry_sessions=0))
    session.add(
        StrategyState(name="breakout#2", enabled=1, parent="breakout", stake_r=9.0, dry_sessions=0)
    )
    session.commit()
    session.close()

    series = _real_series()
    monkeypatch.setattr(strategy_module.universe, "real_close_series", lambda key: series)
    monkeypatch.setattr(strategy_module.universe, "benchmark_close", lambda *a, **k: series)
    asked: list[str] = []

    class StubGate:
        def evaluate(self, strategy_id, params, close, benchmark, n_candidates=1, *, symbol=None, source="real"):
            asked.append(strategy_id)
            return _passing_result(source=source)

    proposal = StrategyAgent(gate=StubGate()).propose(_report(), _candidate("BTC/USD"))

    assert proposal.backtest_passed is True
    # The challenger had the bigger bankroll, so it is the one that was gated —
    # and the only one: a family that clears the gate charges one trial.
    assert proposal.strategy_id == "breakout#2"
    assert asked == ["breakout#2"]
    assert proposal.entry_rule == "close breaks N-day high"  # the parent's rule, by id
    # A rule that got a shot is on record as having been given one.
    session = get_session()
    row = session.get(StrategyState, "breakout#2")
    session.close()
    assert row.last_shot_at is not None
    assert stake.is_dead(row) is False
