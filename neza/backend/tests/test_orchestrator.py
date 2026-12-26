"""Unit tests for the orchestrator loop + SQLite audit trail."""
from __future__ import annotations

import pytest

from app.agents.orchestrator import Orchestrator, default_market, default_portfolio
from app.db import init_db
from app.db.models import AgentMessage
from app.schemas.agent import AgentRole, ExitAction, Side, StrategyProposal


class _BlockingStrategy:
    """A strategy agent whose every candidate fails the backtest gate."""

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
            rationale="gate blocked by test stub",
        )


class _PassingStrategy:
    """A strategy agent whose candidate passed the gate.

    The real StrategyAgent refuses any symbol without real price history (a
    seeded random walk is not evidence), so the loop tests below stub it: they
    are about the loop, not about gating, which has its own tests.
    """

    role = AgentRole.STRATEGY
    name = "StrategyAgent"

    def propose(self, report, candidate):
        # Crypto pairs are quoted by the live market, not by `default_market`
        # (which prices the equity universe), so the stub approves equities only
        # — the same shape the real agent produces when the gate is the filter.
        equity = "/" not in candidate.symbol
        return StrategyProposal(
            strategy_id="momentum_n",
            symbol=candidate.symbol,
            sector=candidate.sector,
            side=Side.BUY,
            entry_rule="",
            exit_rule="",
            params={"lookback": 90},
            expected_holding_days=30,
            confidence=0.95 if equity else 0.0,
            backtest_passed=equity,
            rationale="gate stubbed by test",
        )


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def test_default_loop_executes_and_persists() -> None:
    result = Orchestrator(strategy=_PassingStrategy()).run_loop(
        default_portfolio(), default_market(market_open=True)
    )
    assert result.status == "executed"
    assert result.fill is not None
    assert result.decision is not None

    roles = {m.role.value for m in result.messages}
    assert {"analyst", "strategy", "decision", "risk", "execution", "monitor"} <= roles

    from app.db import get_session

    session = get_session()
    assert session.query(AgentMessage).count() == len(result.messages)
    session.close()


def test_loop_rejects_when_gate_blocks_everything() -> None:
    result = Orchestrator(strategy=_BlockingStrategy()).run_loop(default_portfolio(), default_market(market_open=True))
    assert result.status == "rejected"
    assert result.risk is None  # rejected before the Risk gate


def test_loop_halts_on_daily_loss() -> None:
    portfolio = default_portfolio()
    portfolio.daily_pnl = -50_000.0
    result = Orchestrator(strategy=_PassingStrategy()).run_loop(
        portfolio, default_market(market_open=True)
    )
    assert result.status == "halted"
    assert result.risk is not None
    assert result.risk.halt_reason == "daily_loss"


def test_default_market_respects_explicit_session_state() -> None:
    assert default_market(market_open=False).market_open is False
    assert default_market(market_open=True).market_open is True


def test_loop_rejects_outside_market_hours() -> None:
    """The risk gate's market-hours check must actually be reachable."""
    result = Orchestrator(strategy=_PassingStrategy()).run_loop(
        default_portfolio(), default_market(market_open=False)
    )
    assert result.status == "rejected"
    assert result.risk is not None
    assert "outside market hours" in result.risk.reasons


def test_loop_skips_an_identical_retry_after_a_broker_rejection() -> None:
    """A broker 403 must not be re-attempted identically every tick."""
    from app.schemas.agent import Fill, OrderStatus

    class _RejectingExecution:
        role = AgentRole.EXECUTION
        name = "ExecutionAgent"

        def __init__(self) -> None:
            self.calls = 0

        def execute(self, risk, price):
            self.calls += 1
            return Fill(
                order_id=f"ord_{self.calls}",
                symbol=risk.symbol,
                side=risk.side,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.REJECTED,
                reason="broker refused",
            )

    execution = _RejectingExecution()
    orch = Orchestrator(strategy=_PassingStrategy(), execution=execution)

    first = orch.run_loop(default_portfolio(), default_market(market_open=True))
    assert first.status == "rejected"
    assert execution.calls == 1

    second = orch.run_loop(default_portfolio(), default_market(market_open=True))
    assert second.status == "rejected"
    assert execution.calls == 1, "the identical retry never reached the broker"


def test_accepted_orders_are_booked_with_a_status_marker() -> None:
    """Accepted (pending) orders are booked too, so the ledger matches the broker."""
    from app.db import get_session
    from app.db.models import Trade
    from app.schemas.agent import Fill, OrderStatus

    class _AcceptingExecution:
        role = AgentRole.EXECUTION
        name = "ExecutionAgent"

        def execute(self, risk, price):
            return Fill(
                order_id="ord_accepted",
                symbol=risk.symbol,
                side=risk.side,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.ACCEPTED,
                reason="pending_new",
            )

    result = Orchestrator(strategy=_PassingStrategy(), execution=_AcceptingExecution()).run_loop(
        default_portfolio(), default_market(market_open=True)
    )

    assert result.status == "submitted"

    session = get_session()
    row = session.query(Trade).order_by(Trade.id.desc()).first()
    session.close()
    assert row is not None
    assert '"recorded_status": "accepted"' in row.decision_json
    assert row.price > 0  # decision price stands in when there is no fill price


def test_a_crypto_403_teaches_the_real_available_cash(monkeypatch: pytest.MonkeyPatch) -> None:
    """The broker names the crypto-USD it will actually spend; learn it."""
    from types import SimpleNamespace

    from app.agents import orchestrator as orch_module
    from app.schemas.agent import Fill, OrderStatus

    monkeypatch.setattr(orch_module, "_crypto_cash_ceiling", None)
    monkeypatch.setattr(orch_module, "_crypto_cash_at", 0.0)

    decision = SimpleNamespace(symbol="XRP/USD", side=Side.BUY, price=0.79, quantity=54.0)
    fill = Fill(
        order_id="ord_403",
        symbol="XRP/USD",
        side=Side.BUY,
        quantity=0.0,
        fill_price=0.0,
        slippage_bps=0.0,
        status=OrderStatus.REJECTED,
        reason=(
            'Alpaca POST /v2/orders -> 403: {"available":"35.74","balance":"209.77",'
            '"code":40310000,"message":"insufficient balance for USD (requested: 42.61, '
            'available: 35.74)"}'
        ),
    )

    oc = Orchestrator(strategy=_PassingStrategy())
    oc._remember_attempt(decision, fill)

    assert orch_module._crypto_cash_ceiling == 35.74
    assert orch_module._crypto_cash_at > 0


def test_a_resized_retry_is_not_blocked() -> None:
    """After Risk negotiates a smaller size, the retry must reach the broker."""
    from types import SimpleNamespace

    oc = Orchestrator(strategy=_PassingStrategy())
    oc._last_rejection[("XRP/USD", "buy")] = (0.79, 54.0)

    same = SimpleNamespace(symbol="XRP/USD", side=Side.BUY, price=0.79, quantity=54.0)
    resized = SimpleNamespace(symbol="XRP/USD", side=Side.BUY, price=0.79, quantity=45.2)

    assert oc._blocked_retry(same) is True
    assert oc._blocked_retry(resized) is False


# --- the fast exit tick -----------------------------------------------------

class _RecordingManager:
    """A manager that records the marks it was handed and returns a fixed exit."""

    role = AgentRole.MANAGER
    name = "PositionManagerAgent"

    def __init__(self, exits: list | None = None) -> None:
        self.prices: dict[str, float] = {}
        self.news_scores: object = None
        self.calls = 0
        self._exits = exits if exits is not None else [
            ExitAction(
                symbol="XOM",
                action="target",
                quantity=10.0,
                price=160.6,
                reason="level met",
                r_multiple=2.0,
            )
        ]

    def manage(self, prices=None, news_scores=None, now=None):
        self.calls += 1
        self.prices = dict(prices or {})
        self.news_scores = news_scores
        return list(self._exits)


class _UntouchedAgent:
    """An agent the exit tick must never reach — it only runs the manager."""

    role = AgentRole.ANALYST
    name = "Untouched"

    def __getattr__(self, attribute: str):
        raise AssertionError(f"the exit tick called {attribute} on an agent it should not touch")


def test_manage_open_takes_exits_without_running_the_entry_search() -> None:
    """The fast tick is the manager and nothing else.

    It exists so a premium is marked every minute; the analyst, the strategy
    backtests and the decision agent are exactly what make a full cycle slow,
    so they must not be reachable from it.
    """
    manager = _RecordingManager()
    untouched = _UntouchedAgent()
    orch = Orchestrator(
        analyst=untouched,
        strategy=untouched,
        decision=untouched,
        execution=untouched,
        monitor=untouched,
        manager=manager,
    )

    exits = orch.manage_open(default_market(market_open=True))

    assert [e.action for e in exits] == ["target"]
    assert manager.calls == 1
    # Same marks the cycle manages against, so the two can never disagree.
    assert manager.prices["XOM"] == default_market(market_open=True).quotes["XOM"]["price"]
    assert manager.news_scores == {}, "news exits belong to the loop cadence, not this tick"


def test_manage_open_persists_only_the_ticks_that_traded() -> None:
    """Sixty rows an hour of \"nothing happened\" would bury the loop's own trail."""
    quiet = _RecordingManager(exits=[])
    Orchestrator(manager=quiet).manage_open(default_market(market_open=True))

    from app.db import get_session

    session = get_session()
    assert session.query(AgentMessage).count() == 0
    session.close()

    Orchestrator(manager=_RecordingManager()).manage_open(default_market(market_open=True))

    session = get_session()
    rows = session.query(AgentMessage).all()
    assert [r.role for r in rows] == ["manager"]
    assert rows[0].payload_json.count("target") == 1
    session.close()


def test_manage_open_survives_a_manager_that_blows_up() -> None:
    """A broker outage on a fast tick must cost a minute, not the tick thread."""

    class _ExplodingManager:
        role = AgentRole.MANAGER
        name = "PositionManagerAgent"

        def manage(self, prices=None, news_scores=None, now=None):
            raise RuntimeError("broker unreachable")

    orch = Orchestrator(manager=_ExplodingManager())

    assert orch.manage_open(default_market(market_open=True)) == []


def test_manage_open_stops_at_the_kill_switch() -> None:
    """The kill switch has to stop exits too, or it is not a kill switch."""
    manager = _RecordingManager()
    orch = Orchestrator(manager=manager)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "app.agents.orchestrator.is_kill_switch_active", lambda: True, raising=True
        )
        assert orch.manage_open(default_market(market_open=True)) == []

    assert manager.calls == 0