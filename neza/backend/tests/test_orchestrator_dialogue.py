"""The agents negotiate, and the manager's exits ride along on the result.

Risk is a hard, deterministic gate — but a refusal is not the end of the cycle.
It can name the size that actually fits (Decision resizes and resubmits) or
refuse outright (Decision puts up a different name). Both conversations are
logged as peer messages, and whatever the manager did to already-open positions
travels back on `LoopResult.exits` no matter which exit path the loop takes.

The analyst and the market are pinned here on purpose: these tests are about the
dialogue between Risk and Decision, so nothing may depend on whatever the news
scorer happens to read out of the synthetic headlines.
"""
from __future__ import annotations

import pytest

from app.agents.orchestrator import Orchestrator, default_market, default_portfolio
from app.db import init_db
from app.schemas.agent import (
    AgentRole,
    AnalystReport,
    ExitAction,
    MarketSnapshot,
    PortfolioSnapshot,
    RiskDecision,
    Side,
    StrategyProposal,
    WatchCandidate,
)

WATCHLIST = [
    WatchCandidate(symbol="AAPL", sector="Technology", reason="stub", score=0.9),
    WatchCandidate(symbol="KO", sector="Consumer Staples", reason="stub", score=0.8),
]


class _FixedAnalyst:
    """A clean two-name watchlist with no news at all."""

    role = AgentRole.ANALYST
    name = "MarketAnalystAgent"

    def analyze(self, market) -> AnalystReport:
        return AnalystReport(
            regime="risk-on",
            risk_on=0.7,
            trending=0.6,
            vol_level="normal",
            sector_strength={},
            watchlist=WATCHLIST,
            rationale="stub report",
        )


def _market() -> MarketSnapshot:
    return MarketSnapshot(
        market_open=True,
        quotes={
            "AAPL": {"price": 180.0, "avg_volume": 10_000_000},
            "KO": {"price": 60.0, "avg_volume": 10_000_000},
        },
    )


def _book() -> PortfolioSnapshot:
    return PortfolioSnapshot(nav=1_000_000.0, positions=[], daily_pnl=0.0, drawdown=0.0, trades_today=0)


def _proposal(candidate, *, passed: bool = True) -> StrategyProposal:
    return StrategyProposal(
        strategy_id="momentum_n",
        symbol=candidate.symbol,
        sector=candidate.sector,
        side=Side.BUY,
        entry_rule="",
        exit_rule="",
        params={"lookback": 90},
        expected_holding_days=30,
        confidence=candidate.score,
        backtest_passed=passed,
        rationale="stub strategy",
    )


class _GatedStrategy:
    """Every watchlist candidate clears the backtest gate."""

    role = AgentRole.STRATEGY
    name = "StrategyAgent"

    def propose(self, report, candidate):
        return _proposal(candidate)


class _NoEdgeStrategy:
    """Nothing clears the gate, so the loop stops before Risk ever runs."""

    role = AgentRole.STRATEGY
    name = "StrategyAgent"

    def propose(self, report, candidate):
        return _proposal(candidate, passed=False)



class _CounterRisk:
    """Refuses the size, names the size that fits, then approves the retry."""

    role = AgentRole.RISK
    name = "RiskAgent"

    def __init__(self, max_quantity: float) -> None:
        self.max_quantity = max_quantity
        self.calls = []

    def check(self, decision, ctx) -> RiskDecision:
        self.calls.append(decision)
        if decision.quantity > self.max_quantity:
            return RiskDecision(
                approved=False,
                reasons=[f"sector exposure would breach cap; {self.max_quantity:g} fits"],
                symbol=decision.symbol,
                side=decision.side,
                quantity=0,
                stop_loss=decision.stop_loss,
                target=decision.target,
                atr=decision.atr,
                risk_per_unit=decision.risk_per_unit,
                details={
                    "negotiable": True,
                    "max_quantity": self.max_quantity,
                    "requested_quantity": decision.quantity,
                },
            )
        return RiskDecision(
            approved=True,
            reasons=["within all limits"],
            symbol=decision.symbol,
            side=decision.side,
            quantity=decision.quantity,
            stop_loss=decision.stop_loss,
            target=decision.target,
            atr=decision.atr,
            risk_per_unit=decision.risk_per_unit,
        )


class _HardRisk:
    """Refuses everything and offers nothing — the idea itself is refused."""

    role = AgentRole.RISK
    name = "RiskAgent"

    def __init__(self) -> None:
        self.calls = []

    def check(self, decision, ctx) -> RiskDecision:
        self.calls.append(decision)
        return RiskDecision(
            approved=False,
            reasons=["refused by test stub"],
            symbol=decision.symbol,
            side=decision.side,
            quantity=0,
            stop_loss=decision.stop_loss,
            target=decision.target,
        )


class _RecordingManager:
    """An existing winner that gets trailed."""

    role = AgentRole.MANAGER
    name = "PositionManagerAgent"

    def __init__(self) -> None:
        self.prices: dict[str, float] = {}

    def manage(self, prices=None, news_scores=None, now=None):
        self.prices = dict(prices or {})
        return [
            ExitAction(
                symbol="XOM",
                action="trail",
                price=105.0,
                stop=101.0,
                reason="trailed 1.5R behind the peak",
                r_multiple=2.4,
            )
        ]


class _ExplodingManager:
    role = AgentRole.MANAGER
    name = "PositionManagerAgent"

    def manage(self, prices=None, news_scores=None, now=None):
        raise RuntimeError("broker unreachable")


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def _loop(**agents) -> Orchestrator:
    agents.setdefault("analyst", _FixedAnalyst())
    return Orchestrator(**agents)


def _peers(result, to: str) -> list:
    return [
        m
        for m in result.messages
        if m.kind == "message" and (m.payload or {}).get("to") == to
    ]


def test_a_counter_offer_is_accepted_and_the_smaller_trade_is_placed() -> None:
    """Refusing the *size* must not cost the cycle a viable idea."""
    risk = _CounterRisk(max_quantity=5)
    result = _loop(strategy=_GatedStrategy(), risk=risk).run_loop(_book(), _market())

    assert result.status == "executed"
    assert len(risk.calls) == 2, "the refused size must be resubmitted, not dropped"
    assert risk.calls[1].quantity == pytest.approx(5)
    assert result.decision.quantity == pytest.approx(5)
    assert result.fill.quantity == pytest.approx(5)

    offered = _peers(result, "risk")
    assert offered, "Decision must answer Risk, not silently shrink the order"
    assert "counter-offer" in offered[0].payload["note"]


def test_a_hard_refusal_moves_the_dialogue_to_the_next_name() -> None:
    """When the name is refused, Decision offers an alternative instead of dying."""
    risk = _HardRisk()
    result = _loop(strategy=_GatedStrategy(), risk=risk).run_loop(_book(), _market())

    assert result.status == "rejected"
    assert len(risk.calls) == 2, "a hard refusal should trigger exactly one retry"
    first, second = risk.calls
    assert first.symbol == "AAPL"
    assert second.symbol == "KO", "the refused name must be excluded from the retry"
    assert result.decision.symbol == "KO"

    asked = _peers(result, "decision")
    assert asked and "refused outright" in asked[0].payload["note"]


def test_the_manager_exits_ride_along_on_the_result() -> None:
    manager = _RecordingManager()
    result = _loop(strategy=_GatedStrategy(), manager=manager).run_loop(_book(), _market())

    assert [a.symbol for a in result.exits] == ["XOM"]
    assert result.exits[0].action == "trail"
    assert manager.prices, "the manager needs current prices to measure R"
    assert "AAPL" in manager.prices
    assert any(m.role is AgentRole.MANAGER for m in result.messages)


def test_a_failing_manager_does_not_stop_the_entries() -> None:
    """Managing open positions matters, but never more than keeping the loop alive."""
    result = _loop(strategy=_GatedStrategy(), manager=_ExplodingManager()).run_loop(_book(), _market())

    assert result.status == "executed"
    assert result.exits == []
    assert result.fill is not None


def test_exits_are_reported_even_when_the_entry_is_refused() -> None:
    """Every return path carries the exits — a booked sell must never go unreported."""
    result = _loop(manager=_RecordingManager(), strategy=_NoEdgeStrategy()).run_loop(_book(), _market())

    assert result.status == "rejected"
    assert [a.action for a in result.exits] == ["trail"]

