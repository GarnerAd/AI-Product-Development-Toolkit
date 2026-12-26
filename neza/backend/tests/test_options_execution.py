"""Execution of a long-premium contract order.

A contract is not a share with a different ticker. The venue prices it per
share while the agent layer speaks dollars per contract; it will not carry
bracket legs; an order that outlives its session has no market to fill in; and
a resting limit must never be chased, because resubmitting it would double the
position. Each of those is one test below.
"""
from __future__ import annotations

import pytest

from app.agents.execution import ExecutionAgent
from app.brokers.base import BrokerOrder, BrokerPosition, BrokerUnavailable
from app.schemas.agent import (
    OptionSpec,
    Fill,
    OrderStatus,
    RiskDecision,
    Side,
)

CONTRACT = "AAPL261218C00200000"


def _spec(**overrides) -> OptionSpec:
    base = dict(
        underlying="AAPL",
        contract=CONTRACT,
        expiry="2026-12-18",
        right="call",
        strike=200.0,
        mid=5.0,          # per-share premium — this is the limit
        cost=500.0,       # dollars per contract — this is 1R
        delta=0.35,
        delta_source="vendor",
        spread_pct=0.04,
        open_interest=1200,
        dte=21,
    )
    base.update(overrides)
    return OptionSpec(**base)


def _risk(**overrides) -> RiskDecision:
    base = dict(
        approved=True,
        reasons=[],
        symbol=CONTRACT,
        side=Side.BUY,
        quantity=3.0,
        stop_loss=250.0,     # −50% of the debit, in dollars per contract
        target=1000.0,
        instrument="option",
        option=_spec(),
    )
    base.update(overrides)
    return RiskDecision(**base)


class RecordingBroker:
    """A venue that files every order and answers the way it was told to.

    No fill-chasing loop exists on the option path, so `orders` is the whole
    record of what execution decided to send.
    """

    name = "recording"

    def __init__(
        self,
        *,
        status: OrderStatus = OrderStatus.FILLED,
        raise_first: str | None = None,
        raise_always: str | None = None,
        open_orders: list[BrokerOrder] | None = None,
        positions: list[BrokerPosition] | None = None,
    ) -> None:
        self.orders: list = []
        self.cancelled: list[str] = []
        self.attempts = 0
        self.status = status
        self.raise_first = raise_first
        self.raise_always = raise_always
        self.open_orders = open_orders or []
        self.positions = positions or []

    def is_available(self) -> bool:
        return True

    def place_order(self, order) -> Fill:
        self.orders.append(order)
        self.attempts += 1
        if self.raise_always:
            raise BrokerUnavailable(self.raise_always)
        if self.raise_first and self.attempts == 1:
            raise BrokerUnavailable(self.raise_first)
        if self.status == OrderStatus.ACCEPTED:
            return Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=0.0,
                fill_price=0.0,
                slippage_bps=0.0,
                status=OrderStatus.ACCEPTED,
                reason="accepted",
            )
        return Fill(
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            # The venue would answer with the premium per share it paid.
            fill_price=order.limit_price or 0.0,
            slippage_bps=0.0,
            status=self.status,
        )

    def get_positions(self) -> list[BrokerPosition]:
        return self.positions

    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        return self.open_orders

    def cancel_order(self, order_id: str) -> bool:
        self.cancelled.append(order_id)
        return True


# --- the order itself -------------------------------------------------------

def test_the_order_is_a_day_limit_at_the_mid_with_no_bracket_legs():
    broker = RecordingBroker()
    fill = ExecutionAgent(broker=broker).execute(_risk())

    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == 3.0
    # The venue prices a contract per share: the limit is the $5.00 mid, not the
    # $500 debit. Sending 500 would bid 100× the premium.
    assert fill.fill_price == pytest.approx(5.0)
    # One order and only one: the entry, with no legs behind it. `_protect` and
    # `_place_target` are never reached for a contract, and because the fake
    # files everything sent, any leg they placed would show up here as a second
    # order. The position manager owns every option exit.
    assert len(broker.orders) == 1
    order = broker.orders[0]
    assert order.order_type == "limit"
    assert order.limit_price == pytest.approx(5.0)
    assert order.reference_price == pytest.approx(5.0)
    assert order.time_in_force == "day"
    assert order.side == Side.BUY
    assert order.quantity == 3.0
    # Neither venue rests a stop or a target on an option; the position manager
    # owns every exit, so the entry must arrive with no legs attached.
    assert order.stop_loss is None
    assert order.take_profit is None
    assert broker.cancelled == []


def test_a_resting_limit_is_not_resubmitted():
    broker = RecordingBroker(status=OrderStatus.ACCEPTED)
    fill = ExecutionAgent(broker=broker, max_retries=3).execute(_risk())

    assert fill.status == OrderStatus.ACCEPTED
    assert fill.quantity == 0.0
    # An accepted order is live at the venue: a retry would buy it twice.
    assert broker.attempts == 1
    assert fill.reason is not None and "limit @ 5.00 resting" in fill.reason


# --- refusals ---------------------------------------------------------------

def test_a_wash_trade_is_cleared_once_and_resent():
    resting = BrokerOrder(id="stop-1", symbol=CONTRACT, side="sell", quantity=3.0)
    broker = RecordingBroker(raise_first="potential wash trade detected", open_orders=[resting])
    fill = ExecutionAgent(broker=broker).execute(_risk())

    # The refusal means the order never reached the book, so one resubmission
    # cannot double the position.
    assert fill.status == OrderStatus.FILLED
    assert broker.attempts == 2
    assert broker.cancelled == ["stop-1"]
    assert len(broker.orders) == 2


def test_a_second_refusal_is_reported_not_retried_again():
    broker = RecordingBroker(raise_always="potential wash trade detected")
    fill = ExecutionAgent(broker=broker, max_retries=5).execute(_risk())

    assert fill.status == OrderStatus.REJECTED
    assert fill.quantity == 0.0
    assert "wash trade" in (fill.reason or "")
    assert broker.attempts == 2      # the one retry, and no more


def test_a_plain_outage_is_not_retried():
    broker = RecordingBroker(raise_always="Alpaca keys are not configured")
    fill = ExecutionAgent(broker=broker, max_retries=5).execute(_risk())

    assert fill.status == OrderStatus.REJECTED
    assert "not configured" in (fill.reason or "")
    assert broker.attempts == 1
    assert broker.cancelled == []


def test_a_contract_without_its_selection_never_reaches_the_venue():
    broker = RecordingBroker()
    fill = ExecutionAgent(broker=broker).execute(_risk(option=None))

    assert fill.status == OrderStatus.REJECTED
    assert fill.quantity == 0.0
    assert fill.fill_price == 0.0
    assert "no contract details" in (fill.reason or "")
    assert broker.orders == []


# --- flattening -------------------------------------------------------------

def _buy_fill(symbol: str, quantity: float, fill_price: float) -> Fill:
    return Fill(
        order_id="ord-1",
        symbol=symbol,
        side=Side.BUY,
        quantity=quantity,
        fill_price=fill_price,
        slippage_bps=0.0,
        status=OrderStatus.FILLED,
        reason="no stop",
    )


def test_the_flatten_sends_the_premium_per_share_and_a_day_order():
    broker = RecordingBroker(
        positions=[
            BrokerPosition(symbol=CONTRACT, quantity=3.0, avg_entry_price=5.0, market_value=1500.0)
        ]
    )
    executor = ExecutionAgent(broker=broker)
    # A fill price is dollars per contract; the venue wants dollars per share.
    fill = _buy_fill(CONTRACT, 3.0, 500.0)
    executor._flatten(fill, 3.0, "no stop to rest")

    assert len(broker.orders) == 1
    order = broker.orders[0]
    assert order.side == Side.SELL
    assert order.quantity == 3.0
    assert order.reference_price == pytest.approx(5.0)
    assert order.time_in_force == "day"


def test_an_equity_flatten_still_sends_the_share_price_and_gtc():
    broker = RecordingBroker(
        positions=[
            BrokerPosition(
                symbol="KO", quantity=100.0, avg_entry_price=100.0, market_value=10_000.0
            )
        ]
    )
    fill = _buy_fill("KO", 100.0, 101.0)
    ExecutionAgent(broker=broker)._flatten(fill, 100.0, "no stop to rest")

    order = broker.orders[0]
    assert order.reference_price == pytest.approx(101.0)
    assert order.time_in_force == "gtc"
