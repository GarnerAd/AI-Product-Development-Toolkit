"""Tests for the basket (multi-symbol) trading path."""
from __future__ import annotations

import pytest

from app.agents.orchestrator import Orchestrator, default_market, default_portfolio
from app.db import init_db
from app.schemas.agent import AgentRole, Side, StrategyProposal


class _BasketStrategy:
    """Single-name proposals fail the gate; the basket book has two long legs."""

    role = AgentRole.STRATEGY
    name = "StrategyAgent"

    def propose(self, report, candidate):
        return StrategyProposal(
            strategy_id="momentum_n",
            symbol=candidate.symbol,
            sector=candidate.sector,
            side=Side.BUY,
            entry_rule="",
            exit_rule="",
            params={"lookback": 90},
            expected_holding_days=30,
            confidence=0.9,
            backtest_passed=False,
            rationale="single-name gate blocked by test stub",
        )

    def propose_basket(self, report):
        return [
            StrategyProposal(
                strategy_id="xsec_momentum",
                symbol="KO",
                sector="Consumer",
                side=Side.BUY,
                entry_rule="",
                exit_rule="",
                params={"lookback": 63},
                expected_holding_days=21,
                confidence=0.7,
                backtest_passed=True,
                target_weight=0.5,
                rationale="basket leg stub",
            ),
            StrategyProposal(
                strategy_id="xsec_momentum",
                symbol="PG",
                sector="Consumer",
                side=Side.BUY,
                entry_rule="",
                exit_rule="",
                params={"lookback": 63},
                expected_holding_days=21,
                confidence=0.7,
                backtest_passed=True,
                target_weight=0.5,
                rationale="basket leg stub",
            ),
        ]


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def test_basket_leg_is_gated_and_traded_one_at_a_time() -> None:
    result = Orchestrator(strategy=_BasketStrategy()).run_loop(
        default_portfolio(), default_market(market_open=True)
    )

    assert result.status == "executed"
    assert result.trades_attempted == 1  # one leg per tick, not the whole book
    assert result.decision is not None
    assert result.decision.symbol in {"KO", "PG"}
    assert result.decision.strategy_id == "xsec_momentum"
    assert result.risk is not None and result.risk.approved
    assert result.fill is not None

    roles = {m.role.value for m in result.messages}
    assert {"analyst", "strategy", "decision", "risk", "execution", "monitor"} <= roles


def test_basket_path_is_off_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "basket_enabled", False)

    result = Orchestrator(strategy=_BasketStrategy()).run_loop(
        default_portfolio(), default_market(market_open=True)
    )

    assert result.status == "rejected"
    assert result.trades_attempted == 0
    assert result.decision is None


def test_basket_leg_still_obeys_the_risk_gate() -> None:
    portfolio = default_portfolio()
    portfolio.trades_today = 100  # at the daily trade cap

    result = Orchestrator(strategy=_BasketStrategy()).run_loop(
        portfolio, default_market(market_open=True)
    )

    assert result.status == "rejected"
    assert result.decision is not None
    assert result.risk is not None and not result.risk.approved
    assert any("max trades per day" in reason for reason in result.risk.reasons)


def _uptrend(n: int = 400):
    import pandas as pd

    index = pd.bdate_range("2024-01-02", periods=n)
    return pd.Series([100.0 * 1.001**i for i in range(n)], index=index)


def _panel_agent(monkeypatch: pytest.MonkeyPatch, passed: bool):
    from app.agents.strategy import StrategyAgent
    from app.services import universe
    from app.services.backtest.gate import GateResult

    series = _uptrend()
    monkeypatch.setattr(universe, "real_close_series", lambda key: series)
    monkeypatch.setattr(universe, "benchmark_close", lambda *a, **k: series)

    class StubGate:
        def evaluate_panel(self, strategy_id, params, closes, benchmark, n_candidates=1, *, source="real"):
            return GateResult(
                passed=passed, sharpe=1.5, deflated_sharpe=1.2, dsr=0.97,
                max_drawdown=-0.05, trades=8, oos_sharpe=1.0,
                reasons=[] if passed else ["stubbed failure"], source=source,
            )

    agent = StrategyAgent(gate=StubGate())
    monkeypatch.setattr(StrategyAgent, "_state", staticmethod(lambda sid: (True, {})))
    return agent


def _report():
    from app.schemas.agent import AnalystReport

    return AnalystReport(
        regime="test", risk_on=0.5, trending=0.9, vol_level="moderate",
        sector_strength={}, watchlist=[], rationale="test",
    )


def test_propose_basket_returns_normalised_long_legs(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _panel_agent(monkeypatch, passed=True)
    legs = agent.propose_basket(_report())

    assert legs, "a passing panel strategy in an uptrend must offer legs"
    assert {leg.strategy_id for leg in legs} == {"xsec_momentum"}
    assert all(leg.backtest_passed and leg.side == Side.BUY for leg in legs)
    assert all(0 < leg.target_weight <= 1.0 for leg in legs)
    assert sum(leg.target_weight for leg in legs) == pytest.approx(1.0, abs=1e-3)
    # Top-3 equal weight, normalised across the book.
    assert len(legs) == 3
    assert all(leg.target_weight == pytest.approx(1 / 3, abs=1e-3) for leg in legs)


def test_propose_basket_is_empty_when_the_gate_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _panel_agent(monkeypatch, passed=False)
    assert agent.propose_basket(_report()) == []


def test_basket_skips_legs_already_at_target() -> None:
    portfolio = default_portfolio()
    # Hold the leg the orchestrator would otherwise pick first, at full size.
    from app.schemas.agent import Position

    portfolio.positions.append(Position(symbol="KO", sector="Consumer", quantity=5000.0, price=60.0))

    result = Orchestrator(strategy=_BasketStrategy()).run_loop(
        portfolio, default_market(market_open=True)
    )

    # Either the other leg trades, or nothing does — but never a second order on KO.
    if result.decision is not None:
        assert result.decision.symbol != "KO"
