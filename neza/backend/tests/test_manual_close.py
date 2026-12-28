"""Closing a position by hand from the dashboard.

Two halves, because the feature only works if both hold: the route has to
flatten exactly what is held and tidy up after itself, and the loop has to
stop buying the name back. Both are exercised against an in-process paper
broker and an in-memory flag store, never Alpaca.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.agents.orchestrator import Orchestrator, default_market, default_portfolio
from app.api.routes import broker as broker_routes
from app.brokers import PaperBroker
from app.brokers.base import BrokerOrder, BrokerPosition
from app.db import init_db
from app.schemas.agent import AgentRole, Fill, Order, OrderStatus, Side, StrategyProposal, new_id
from app.schemas.broker import AccountView, CloseRequest, OrderRequest, PositionView
from app.services import broker_book, exit_plan, overrides


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


class _CryptoBroker:
    """A venue that reports crypto the way Alpaca does: "DOGEUSD", no slash."""

    name = "fake"

    def __init__(self) -> None:
        self.orders: list[Order] = []
        self.held = True

    def is_available(self) -> bool:
        return True

    def get_positions(self) -> list[BrokerPosition]:
        if not self.held:
            return []
        return [
            BrokerPosition(
                symbol="DOGEUSD",
                quantity=100.0,
                avg_entry_price=0.05,
                market_value=5.0,
                asset_class="crypto",
            )
        ]

    def place_order(self, order: Order) -> Fill:
        self.orders.append(order)
        self.held = False
        return Fill(
            order_id="ord_crypto",
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            fill_price=0.049,
            slippage_bps=0.0,
            status=OrderStatus.FILLED,
        )

    def get_orders(self, status: str = "all", limit: int = 50) -> list:
        return []


def _seed(broker: PaperBroker, symbol: str = "NVDA", quantity: float = 2.5) -> None:
    """Open a position the way the loop would, so the broker really holds it."""
    broker.place_order(
        Order(symbol=symbol, side=Side.BUY, quantity=quantity, reference_price=100.0)
    )


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    broker: object | None = None,
    equity: float = 1000.0,
    kill: bool = False,
) -> object:
    """Point the route at a broker and a marked-to-market view of the book."""
    broker = broker if broker is not None else PaperBroker(initial_cash=1000.0)
    account = AccountView(
        equity=equity,
        cash=equity,
        buying_power=equity,
        crypto_status="ACTIVE",
        mode="paper",
        broker="paper",
        connected=True,
    )
    views = [
        PositionView(
            symbol=p.symbol,
            quantity=round(p.quantity, 6),
            avg_entry_price=p.avg_entry_price,
            last_price=100.0,
            market_value=p.quantity * 100.0,
            unrealized_pl=0.0,
            unrealized_pl_pct=0.0,
            asset_class=p.asset_class,
        )
        for p in broker.get_positions()
    ]
    monkeypatch.setattr(broker_routes, "get_broker", lambda: broker)
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: {
            "account": account,
            "positions": views,
            # Nothing in a test book has an exit working: held == on offer.
            "owned": views,
        },
    )
    monkeypatch.setattr(broker_routes, "_last_price", lambda symbol: 100.0)
    monkeypatch.setattr(broker_routes, "is_kill_switch_active", lambda: kill)
    monkeypatch.setattr(broker_routes, "_us_equities_open", lambda: True)
    broker_book.invalidate()
    return broker


class _RecordingPaperBroker(PaperBroker):
    """Paper broker that remembers the order calls, to prove what came first."""

    def __init__(self, initial_cash: float = 1000.0) -> None:
        super().__init__(initial_cash=initial_cash)
        self.events: list[tuple[str, str]] = []

    def place_order(self, order: Order) -> Fill:
        self.events.append(("place", order.side.value))
        return super().place_order(order)

    def cancel_order(self, order_id: str) -> bool:
        self.events.append(("cancel", order_id))
        return super().cancel_order(order_id)


def test_the_resting_legs_are_cancelled_before_the_sell_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open stop holds the shares at Alpaca; a sell placed first is refused."""
    broker = _RecordingPaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    assert broker.place_protective_stop("NVDA", 2.5, 95.0) is not None
    broker.events.clear()
    _setup(monkeypatch, broker=broker)

    broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert [e[0] for e in broker.events][:2] == ["cancel", "place"], broker.events
    assert broker.get_positions() == []


def _plan(symbol: str = "NVDA", entry: float = 100.0, stop: float = 96.0) -> exit_plan.ExitPlan:
    return exit_plan.ExitPlan(
        symbol=symbol,
        side="buy",
        entry=entry,
        stop=stop,
        target=entry + (entry - stop) * 2.5,
        atr=(entry - stop) / 2.0,
        risk_per_unit=abs(entry - stop),
        quantity=2.5,
        opened_at=datetime.now(timezone.utc).isoformat(),
    )


def test_closing_sells_exactly_what_is_held_and_empties_the_book(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    _setup(monkeypatch, broker=broker)

    outcome = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert outcome.status == "submitted"
    assert outcome.fill is not None
    assert outcome.fill.side == "sell"
    assert outcome.fill.quantity == 2.5
    assert outcome.fill.status == "filled"
    assert broker.get_positions() == [], "the position must be gone"
    sells = [o for o in broker.get_orders() if o.side == "sell"]
    assert len(sells) == 1 and sells[0].filled_quantity == 2.5
    assert outcome.warnings == []


def test_a_flat_symbol_has_nothing_to_close(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = PaperBroker(initial_cash=1000.0)
    _setup(monkeypatch, broker=broker)

    with pytest.raises(HTTPException) as excinfo:
        broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert excinfo.value.status_code == 404
    assert broker.get_orders() == []


def test_the_close_carries_no_size_limit_that_could_refuse_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 40%-of-equity position is over the gate's cap and still closes.

    The manual ticket answers that with a warning — a blocker in LIVE — so a
    close routed through `trade_gate` could not get out of the very position
    the operator most wants gone.
    """
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 4.0)  # 400 of a 1000 book
    _setup(monkeypatch, broker=broker, equity=1000.0)

    outcome = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert outcome.fill is not None and outcome.fill.status == "filled"
    assert broker.get_positions() == []


def test_a_close_is_allowed_while_the_kill_switch_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kill switch halts new risk; getting out of a position is not new risk."""
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    _setup(monkeypatch, broker=broker, kill=True)

    outcome = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert outcome.fill is not None and outcome.fill.status == "filled"
    assert broker.get_positions() == []


@pytest.mark.parametrize("residue", [1e-09, 9e-09])
def test_a_dust_residue_has_nothing_to_close(
    monkeypatch: pytest.MonkeyPatch, residue: float
) -> None:
    """A sliver of a sold crypto pair is residue, not a position to send an order for.

    Alpaca truncates qty to eight decimals, so a close of anything under 1e-08
    leaves as "0" and is refused 422 "qty must be > 0". A strict `<` counted it
    as held — on the side of the line that sends the order.
    """

    class _Dust(_CryptoBroker):
        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(
                    symbol="DOGEUSD",
                    quantity=residue,
                    avg_entry_price=0.05,
                    market_value=0.0,
                    asset_class="crypto",
                )
            ]

    broker = _Dust()
    _setup(monkeypatch, broker=broker)

    with pytest.raises(HTTPException) as excinfo:
        broker_routes.close_position(CloseRequest(symbol="DOGE/USD"))

    assert excinfo.value.status_code == 404
    assert broker.orders == [], f"an order for {residue:g} would be a 422"


def test_a_crypto_position_is_closed_in_the_pair_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alpaca reports "DOGEUSD" and takes the order as "DOGE/USD"."""
    broker = _CryptoBroker()
    _setup(monkeypatch, broker=broker)

    outcome = broker_routes.close_position(CloseRequest(symbol="DOGEUSD"))

    assert len(broker.orders) == 1
    assert broker.orders[0].symbol == "DOGE/USD"
    assert broker.orders[0].time_in_force == "gtc", "crypto has no session to be open in"
    assert outcome.fill is not None and outcome.fill.quantity == 100.0
    assert overrides.is_blocked("DOGE/USD")


def test_the_close_cancels_a_resting_stop_and_drops_the_exit_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    stop = broker.place_protective_stop("NVDA", 2.5, 95.0)
    assert stop is not None
    exit_plan.save(_plan("NVDA"))
    _setup(monkeypatch, broker=broker)

    broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert broker.get_positions() == []
    resting = [o for o in broker.get_orders(status="open") if o.type == "stop_limit"]
    assert resting == [], "a stop outliving the position is a sell that opens a short"
    assert exit_plan.load("NVDA") is None
    assert overrides.is_blocked("NVDA"), "the loop must not buy the name straight back"


def test_a_manual_sell_that_empties_the_position_stands_the_loop_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ticket's SELL of the whole position is a close by another route."""
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    _setup(monkeypatch, broker=broker)

    outcome = broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="sell", quantity=2.5, override=True)
    )

    assert outcome.status == "submitted"
    assert broker.get_positions() == []
    assert overrides.is_blocked("NVDA")


def test_a_partial_sell_leaves_the_symbol_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Selling half a position is a trim, not an exit: the bot keeps managing it."""
    broker = PaperBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    _setup(monkeypatch, broker=broker)

    broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="sell", quantity=1.0, override=True)
    )

    assert broker.get_positions()[0].quantity == pytest.approx(1.5)
    assert not overrides.is_blocked("NVDA")


def test_a_manual_buy_releases_the_stand_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Buying it back by hand is the operator asking for it in the book again."""
    broker = PaperBroker(initial_cash=1000.0)
    _setup(monkeypatch, broker=broker)
    overrides.mark_closed("NVDA", minutes=60)
    assert overrides.is_blocked("NVDA")

    broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="buy", quantity=0.1, stop_loss=95.0)
    )

    assert not overrides.is_blocked("NVDA")


def test_a_stand_down_expires_on_its_own() -> None:
    now = 1_700_000_000.0
    overrides.mark_closed("NVDA", minutes=60, now=now)

    assert overrides.is_blocked("NVDA", now=now + 59 * 60)
    assert not overrides.is_blocked("NVDA", now=now + 61 * 60)
    assert overrides.blocks(now=now + 61 * 60) == []
    # "DOGE/USD" and the venue's "DOGEUSD" are the same name.
    overrides.mark_closed("DOGE/USD", minutes=60, now=now)
    assert overrides.is_blocked("DOGEUSD", now=now)


def test_the_blocks_route_lists_and_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overrides, "_default_minutes", lambda: 60.0)
    overrides.mark_closed("AMD")

    listed = broker_routes.operator_blocks()["blocks"]
    assert [b["symbol"] for b in listed] == ["AMD"]

    assert broker_routes.release_block("AMD") == {"released": True, "symbol": "AMD"}
    assert broker_routes.operator_blocks()["blocks"] == []
    assert broker_routes.release_block("AMD")["released"] is False


class _PassingEquities:
    """Approves every equity candidate — the loop's own choice, not the test's."""

    role = AgentRole.STRATEGY
    name = "StrategyAgent"

    def propose(self, report, candidate) -> StrategyProposal:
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


class _NoBook:
    """A manager that reviews nothing: the test is about the entry filter.

    The real one talks to whatever broker the environment is pointed at, and a
    test must not cancel a live stop to prove a filter.
    """

    role = AgentRole.MANAGER
    name = "PositionManagerAgent"

    def manage(self, prices=None, news_scores=None) -> list:
        return []


class _RecordingExecution:
    """Fills anything the risk gate approves and remembers which names it was."""

    role = AgentRole.EXECUTION
    name = "ExecutionAgent"

    def __init__(self) -> None:
        self.orders: list[str] = []

    def execute(self, risk, price=None) -> Fill:
        self.orders.append(risk.symbol)
        return Fill(
            order_id=f"ord_{len(self.orders)}",
            symbol=risk.symbol,
            side=risk.side,
            quantity=risk.quantity,
            fill_price=float(price or 100.0),
            slippage_bps=0.0,
            status=OrderStatus.FILLED,
        )


def _loop(strategy, execution) -> object:
    return Orchestrator(strategy=strategy, manager=_NoBook(), execution=execution).run_loop(
        default_portfolio(), default_market(market_open=True)
    )


def _flag_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A dict in place of the flags table, so exit plans can be observed.

    The suite stubs the flag store out to keep tests off SQLite; `exit_plan`
    looks the functions up on the module per call, so swapping them back in
    here makes "the plan survived the close" a claim the test can check.
    """
    import app.services.flags as flags_module

    store: dict[str, str] = {}
    monkeypatch.setattr(flags_module, "get_flag", lambda name: store.get(name))
    monkeypatch.setattr(
        flags_module, "set_flag", lambda name, value: store.__setitem__(name, value)
    )
    return store


class _ShutMarketBroker(PaperBroker):
    """A venue with the market shut: a market order is accepted and rests.

    Alpaca answers exactly this pre-open — the order is live, it holds the
    shares it covers, and the position stays on the book until the open. That
    gap is hours long, and the stand-down has to cover it.
    """

    def __init__(self, initial_cash: float = 1000.0) -> None:
        super().__init__(initial_cash=initial_cash)

    def place_order(self, order: Order) -> Fill:
        if order.side == Side.BUY and not any(o.side == "buy" for o in self._orders):
            return super().place_order(order)  # seeds the position as usual
        row = BrokerOrder(
            id=new_id("ord"),
            symbol=order.symbol,
            side=order.side.value,
            quantity=order.quantity,
            type=order.order_type,
            time_in_force=order.time_in_force or "day",
            status="accepted",
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        self._orders.append(row)
        return Fill(
            order_id=row.id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            fill_price=100.0,
            slippage_bps=0.0,
            status=OrderStatus.ACCEPTED,
            reason="market closed",
        )


def test_a_close_sent_before_the_open_stands_the_loop_down_while_it_rests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accepted is not filled, and the gap between the two can be hours.

    The operator closed four positions at 11:41 UTC with the US market shut. The
    sells rested until the open, the book still showed the positions, and
    because the stand-down waited for a fill it never came — so the loop was
    free to buy the same names back the whole time, and bought XRP three times.
    """
    _flag_store(monkeypatch)
    broker = _ShutMarketBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    exit_plan.save(_plan("NVDA"))
    _setup(monkeypatch, broker=broker)

    outcome = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert outcome.fill is not None and outcome.fill.status == "accepted"
    assert broker.get_positions(), "a resting sell has not flattened anything yet"
    assert overrides.is_blocked("NVDA"), "the bot stands down from acceptance, not from the fill"
    assert exit_plan.load("NVDA") is not None, "the plan still belongs to a position that is held"
    assert any("stands down" in w for w in outcome.warnings), outcome.warnings


def test_a_second_press_while_the_close_rests_sends_no_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 403 the operator got from their second click, answered properly.

    The resting sell holds the shares, so Alpaca refuses a duplicate with
    "insufficient qty available for order" — and had it been accepted, the
    position would have been sold twice.
    """
    broker = _ShutMarketBroker(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    _setup(monkeypatch, broker=broker)

    broker_routes.close_position(CloseRequest(symbol="NVDA"))
    sells = [o for o in broker.get_orders() if o.side == "sell"]
    assert len(sells) == 1

    again = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert len([o for o in broker.get_orders() if o.side == "sell"]) == 1, "no second sell"
    assert again.status == "submitted" and again.fill is None
    assert any("already working" in w for w in again.warnings), again.warnings
    assert overrides.is_blocked("NVDA")


def test_a_rejected_close_leaves_the_loop_managing_the_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refusal from the venue is not a close: the bot must keep managing it."""

    class _Refusing(PaperBroker):
        def place_order(self, order: Order) -> Fill:
            if order.side == Side.SELL:
                return Fill(
                    order_id="ord_no",
                    symbol=order.symbol,
                    side=order.side,
                    quantity=0.0,
                    fill_price=0.0,
                    slippage_bps=0.0,
                    status=OrderStatus.REJECTED,
                    reason="insufficient qty available for order",
                )
            return super().place_order(order)

    _flag_store(monkeypatch)
    broker = _Refusing(initial_cash=1000.0)
    _seed(broker, "NVDA", 2.5)
    exit_plan.save(_plan("NVDA"))
    _setup(monkeypatch, broker=broker)

    outcome = broker_routes.close_position(CloseRequest(symbol="NVDA"))

    assert outcome.fill is not None and outcome.fill.status == "rejected"
    assert not overrides.is_blocked("NVDA"), "nothing was sold, so nothing is stood down"
    assert exit_plan.load("NVDA") is not None
    assert any("rejected" in w for w in outcome.warnings), outcome.warnings


def test_the_loop_does_not_re_buy_a_name_the_operator_closed() -> None:
    """The cycle that would have bought it again trades nothing instead."""
    first_exec = _RecordingExecution()
    first = _loop(_PassingEquities(), first_exec)
    assert first.decision is not None
    symbol = first.decision.symbol
    assert first_exec.orders == [symbol]

    overrides.mark_closed(symbol, minutes=60)
    second_exec = _RecordingExecution()
    second = _loop(_PassingEquities(), second_exec)

    assert symbol not in second_exec.orders, "the closed name must not be bought back"
    assert second.decision is None or second.decision.symbol != symbol

