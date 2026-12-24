"""Unit tests for order execution logic (paper broker + partial fills)."""
from __future__ import annotations

from app.agents.execution import ExecutionAgent
from app.brokers.base import BrokerOrder, BrokerPosition, BrokerUnavailable
from app.brokers.paper import PaperBroker
from app.schemas.agent import Fill, OrderStatus, RiskDecision, Side

import pytest


def _risk(symbol: str = "KO", qty: int = 100, side: Side = Side.BUY, price: float = 100.0) -> RiskDecision:
    return RiskDecision(approved=True, reasons=[], symbol=symbol, side=side, quantity=qty, stop_loss=95.0)


def test_full_fill_via_paper_broker() -> None:
    executor = ExecutionAgent(broker=PaperBroker(max_fill_per_order=1000))
    fill = executor.execute(_risk(qty=100), price=100.0)
    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == 100
    assert fill.fill_price > 100.0  # slippage pushes a buy up


def test_partial_fill_retries_to_completion() -> None:
    executor = ExecutionAgent(broker=PaperBroker(max_fill_per_order=300), max_retries=5)
    fill = executor.execute(_risk(qty=1000), price=100.0)
    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == 1000


def test_broker_unavailable_rejects() -> None:
    class OfflineBroker:
        name = "offline"

        def is_available(self) -> bool:
            return False

        def place_order(self, order):
            raise BrokerUnavailable("offline")

    executor = ExecutionAgent(broker=OfflineBroker())
    fill = executor.execute(_risk(qty=10), price=100.0)
    assert fill.status == OrderStatus.REJECTED


def test_broker_unavailable_reason_is_recorded() -> None:
    class OfflineBroker:
        name = "offline"

        def is_available(self) -> bool:
            return False

        def place_order(self, order):
            raise BrokerUnavailable("Alpaca keys are not configured")

    fill = ExecutionAgent(broker=OfflineBroker()).execute(_risk(qty=10), price=100.0)

    assert fill.status == OrderStatus.REJECTED
    assert "not configured" in (fill.reason or "")


def test_accepted_order_is_not_resubmitted() -> None:
    """An accepted-but-unfilled order is live at the broker: never resubmit it."""
    calls = {"n": 0}

    class AcceptingBroker:
        name = "accepting"

        def is_available(self) -> bool:
            return True

        def place_order(self, order):
            calls["n"] += 1
            return Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.ACCEPTED,
                reason="order accepted; awaiting fill",
            )

    fill = ExecutionAgent(broker=AcceptingBroker(), max_retries=3).execute(_risk(qty=10), price=100.0)

    assert calls["n"] == 1, "accepted order must not be resubmitted"
    assert fill.status == OrderStatus.ACCEPTED
    assert fill.reason == "order accepted; awaiting fill"


def test_reconcile_detects_drift() -> None:
    broker = PaperBroker()
    executor = ExecutionAgent(broker=broker)
    executor.execute(_risk(symbol="ABC", qty=100), price=100.0)
    drift = executor.reconcile({"ABC": 120})
    assert drift == {"ABC": {"expected": 120, "actual": 100}}


# --- protective stops for crypto -------------------------------------------

def _crypto_risk(qty: float = 0.04, stop: float | None = 1400.0) -> RiskDecision:
    return RiskDecision(
        approved=True,
        reasons=[],
        symbol="ETH/USD",
        side=Side.BUY,
        quantity=qty,
        stop_loss=stop,
    )


def test_crypto_buy_places_a_resting_stop() -> None:
    """Crypto has no OTO leg, so the stop must be its own working order."""
    broker = PaperBroker()
    fill = ExecutionAgent(broker=broker).execute(_crypto_risk(), price=1463.0)

    stops = [o for o in broker.get_orders() if o.type == "stop_limit"]
    assert len(stops) == 1
    assert stops[0].symbol == "ETH/USD"
    assert stops[0].side == "sell"
    assert fill.quantity > 0
    assert "protected" in (fill.reason or "")


def test_equity_buy_uses_the_oto_leg_instead() -> None:
    broker = PaperBroker()
    ExecutionAgent(broker=broker).execute(_risk(), price=100.0)

    assert not [o for o in broker.get_orders() if o.type == "stop_limit"]


def test_fractional_equity_buy_places_a_resting_stop() -> None:
    """Alpaca refuses OTO legs on a fractional order, so the stop is its own.

    Losing the leg must not mean losing the stop: the position is protected by
    a separate stop_limit sell, the same way a crypto entry is.
    """
    broker = PaperBroker()
    fill = ExecutionAgent(broker=broker).execute(_risk(qty=0.3277), price=100.0)

    stops = [o for o in broker.get_orders() if o.type == "stop_limit"]
    assert len(stops) == 1
    assert stops[0].symbol == "KO"
    assert stops[0].side == "sell"
    assert "protected" in (fill.reason or "")


def test_crypto_buy_is_flattened_when_the_stop_cannot_be_placed() -> None:
    """No stop available means no position — the invariant wins over the trade."""

    class NoStopBroker(PaperBroker):
        def place_protective_stop(self, symbol, quantity, stop_price):
            return None

    broker = NoStopBroker()
    fill = ExecutionAgent(broker=broker).execute(_crypto_risk(), price=1463.0)

    assert "flattened" in (fill.reason or "")
    orders = broker.get_orders()
    assert [o.side for o in orders] == ["sell", "buy"], "bought then sold back"
    assert not [o for o in orders if o.type == "stop_limit"]


def test_crypto_buy_without_a_stop_price_is_flattened() -> None:
    broker = PaperBroker()
    fill = ExecutionAgent(broker=broker).execute(_crypto_risk(stop=None), price=1463.0)

    assert "no stop price" in (fill.reason or "")
    assert [o.side for o in broker.get_orders()] == ["sell", "buy"]


def test_accepted_crypto_entry_is_still_protected() -> None:
    """Regression: a `pending_new` market order reports 0 filled.

    Trusting that number skipped the stop entirely and left a real position
    unprotected, so the stop is now keyed off the broker's position instead.
    """

    class PendingBroker:
        name = "pending"

        def __init__(self) -> None:
            self.stops: list[tuple] = []
            self.sells: list = []

        def is_available(self) -> bool:
            return True

        def place_order(self, order):
            if order.side == Side.SELL:
                self.sells.append(order)
                return Fill(
                    order_id=order.order_id,
                    symbol=order.symbol,
                    side=Side.SELL,
                    quantity=order.quantity,
                    fill_price=1463.0,
                    slippage_bps=0.0,
                    status=OrderStatus.FILLED,
                )
            return Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=Side.BUY,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.ACCEPTED,
                reason="order pending_new; awaiting fill",
            )

        def get_positions(self):
            return [
                BrokerPosition(
                    symbol="ETHUSD",  # Alpaca reports crypto positions without the slash
                    quantity=0.018354,
                    avg_entry_price=1463.0,
                    market_value=26.85,
                )
            ]

        def place_protective_stop(self, symbol, quantity, stop_price):
            self.stops.append((symbol, quantity, stop_price))
            return BrokerOrder(
                id="s1",
                symbol=symbol,
                side="sell",
                quantity=quantity,
                type="stop_limit",
                time_in_force="gtc",
                status="new",
            )

    broker = PendingBroker()
    fill = ExecutionAgent(broker=broker).execute(_crypto_risk(), price=1463.0)

    assert len(broker.stops) == 1
    symbol, quantity, stop_price = broker.stops[0]
    assert symbol == "ETH/USD"
    assert quantity == pytest.approx(0.018354)
    assert stop_price == pytest.approx(1400.0)
    assert "protected" in (fill.reason or "")
    assert broker.sells == [], "a position being protected must not be flattened"


# --- wash-trade rejection: our own resting stop blocks a second entry -------

class WashTradeBroker:
    """Rejects the first buy the way Alpaca does when an opposite order rests."""

    name = "wash-trade"

    def __init__(self) -> None:
        self.placed: list = []
        self.cancelled: list[str] = []
        self.stops: list[tuple] = []

    def is_available(self) -> bool:
        return True

    def place_order(self, order):
        self.placed.append(order)
        if len(self.placed) == 1:
            return Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.REJECTED,
                reason=(
                    'Alpaca POST /v2/orders -> 403: {"code":40310000,'
                    '"message":"potential wash trade detected. use complex orders",'
                    '"reject_reason":"opposite side limit order exists. use complex orders"}'
                ),
            )
        return Fill(
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            fill_price=1476.0,
            slippage_bps=0.0,
            status=OrderStatus.FILLED,
        )

    def get_orders(self, status: str = "all", limit: int = 50):
        return [
            BrokerOrder(
                id="stop-1",
                symbol="ETHUSD",
                side="sell",
                quantity=0.018354,
                type="stop_limit",
                time_in_force="gtc",
                status="new",
            )
        ]

    def cancel_order(self, order_id: str) -> bool:
        self.cancelled.append(order_id)
        return True

    def get_positions(self):
        return [BrokerPosition(symbol="ETHUSD", quantity=0.018354, avg_entry_price=1476.0, market_value=27.1)]

    def place_protective_stop(self, symbol, quantity, stop_price):
        self.stops.append((symbol, quantity, stop_price))
        return BrokerOrder(
            id="stop-2",
            symbol=symbol,
            side="sell",
            quantity=quantity,
            type="stop_limit",
            time_in_force="gtc",
            status="new",
        )


def test_wash_trade_rejection_clears_the_stop_and_retries() -> None:
    """Regression: an existing position's stop made every add-on buy impossible.

    Alpaca answers a second ETH buy with 403 "potential wash trade detected"
    while the protective sell stop still rests, so the order is now retried
    once with the opposite side cleared — and the stop is re-armed afterwards.
    """
    broker = WashTradeBroker()
    fill = ExecutionAgent(broker=broker, max_retries=3).execute(_crypto_risk(), price=1476.0)

    assert len(broker.placed) == 2, "the rejected entry must be resubmitted once"
    assert broker.cancelled == ["stop-1"], "the blocking stop must be cancelled"
    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == pytest.approx(0.04)
    assert len(broker.stops) == 1, "protection must be re-armed after the retry"


def test_wash_trade_retry_happens_only_once() -> None:
    """A broker that keeps refusing must not loop forever."""

    class AlwaysWashTradeBroker(WashTradeBroker):
        def place_order(self, order):
            self.placed.append(order)
            return Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.REJECTED,
                reason="403 potential wash trade detected",
            )

    broker = AlwaysWashTradeBroker()
    fill = ExecutionAgent(broker=broker, max_retries=3).execute(_crypto_risk(), price=1476.0)

    assert len(broker.placed) == 2, "exactly one retry, then give up"
    assert broker.cancelled == ["stop-1"]
    assert fill.status == OrderStatus.REJECTED
    assert "wash trade" in (fill.reason or "")


class RaisingWashTradeBroker(WashTradeBroker):
    """Alpaca really raises on the 403, so that door needs its own key."""

    def place_order(self, order):
        self.placed.append(order)
        if len(self.placed) == 1:
            raise BrokerUnavailable(
                'Alpaca POST /v2/orders -> 403: {"code":40310000,'
                '"message":"potential wash trade detected. use complex orders",'
                '"reject_reason":"opposite side limit order exists. use complex orders"}'
            )
        return Fill(
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            fill_price=1476.0,
            slippage_bps=0.0,
            status=OrderStatus.FILLED,
        )


def test_wash_trade_403_exception_is_retried_after_clearing_the_stop() -> None:
    """The live failure: a 403 raise, not a rejected fill, blocked every add-on.

    This is the exact shape seen against the paper account — the second ETH buy
    came back as `BrokerUnavailable("...403 ... wash trade ...")`, so the retry
    has to be wired into the exception path as well as the fill path.
    """
    broker = RaisingWashTradeBroker()
    fill = ExecutionAgent(broker=broker, max_retries=3).execute(_crypto_risk(), price=1476.0)

    assert len(broker.placed) == 2
    assert broker.cancelled == ["stop-1"]
    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == pytest.approx(0.04)
    assert len(broker.stops) == 1, "the stop must be re-armed after the retry"


def test_wash_trade_failure_after_clearing_still_rearms_the_stop() -> None:
    """If the retry fails too, the cleared stop must go back on the position."""

    class StillBlockedBroker(RaisingWashTradeBroker):
        def place_order(self, order):
            self.placed.append(order)
            raise BrokerUnavailable(
                'Alpaca POST /v2/orders -> 403: {"message":"potential wash trade detected"}'
            )

    broker = StillBlockedBroker()
    fill = ExecutionAgent(broker=broker, max_retries=3).execute(_crypto_risk(), price=1476.0)

    assert fill.status == OrderStatus.REJECTED
    assert broker.cancelled == ["stop-1"]
    assert len(broker.stops) == 1, "a stripped position must never stay naked"
    assert "wash trade" in (fill.reason or "") and "protected" in (fill.reason or "")