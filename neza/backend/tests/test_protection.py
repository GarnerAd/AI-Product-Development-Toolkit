"""Protective stops must not outlive the position they protect."""
from __future__ import annotations

import pytest

from app.agents.execution import ExecutionAgent
from app.brokers import PaperBroker
from app.brokers.base import BrokerPosition, BrokerUnavailable
from app.schemas.agent import Order, RiskDecision, Side
from app.services import protection


def _buy(qty: float = 0.04, stop: float | None = 1400.0, symbol: str = "ETH/USD") -> RiskDecision:
    return RiskDecision(
        approved=True, reasons=[], symbol=symbol, side=Side.BUY, quantity=qty, stop_loss=stop
    )


def _sell(qty: float = 0.04, symbol: str = "ETH/USD") -> RiskDecision:
    return RiskDecision(
        approved=True, reasons=[], symbol=symbol, side=Side.SELL, quantity=qty, stop_loss=None
    )


def _open_stops(broker: PaperBroker) -> list:
    return [o for o in broker.get_orders(status="open") if o.type == "stop_limit"]


def test_full_exit_cancels_the_orphaned_stop() -> None:
    broker = PaperBroker()
    agent = ExecutionAgent(broker=broker)
    agent.execute(_buy(), price=1463.0)
    assert len(_open_stops(broker)) == 1

    fill = agent.execute(_sell(), price=1463.0)

    assert _open_stops(broker) == []
    assert "orphaned exit order" in (fill.reason or "")


def test_partial_exit_keeps_the_stop_protecting_the_remainder() -> None:
    broker = PaperBroker()
    agent = ExecutionAgent(broker=broker)
    agent.execute(_buy(qty=0.04), price=1463.0)

    agent.execute(_sell(qty=0.02), price=1463.0)

    assert len(_open_stops(broker)) == 1, "a partial exit still needs its stop"


def test_position_is_closed_matches_across_symbol_conventions() -> None:
    """Alpaca reports ETHUSD; our orders say ETH/USD."""

    class _Broker:
        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(
                    symbol="ETHUSD", quantity=0.01, avg_entry_price=1.0, market_value=1.0
                )
            ]

    assert protection.position_is_closed(_Broker(), "ETH/USD") is False


def test_unknown_book_keeps_the_stop() -> None:
    """If the broker cannot answer, do not cancel protection on a guess."""

    class _Broker:
        def get_positions(self):
            raise BrokerUnavailable("down")

    assert protection.position_is_closed(_Broker(), "ETH/USD") is False


def test_tidy_is_a_noop_while_the_position_is_open() -> None:
    broker = PaperBroker()
    broker.place_order(
        Order(symbol="ETH/USD", side=Side.BUY, quantity=0.04, reference_price=1463.0)
    )
    broker.place_protective_stop("ETH/USD", 0.04, 1400.0)

    assert protection.tidy_after_close(broker, "ETH/USD") == 0
    assert len(_open_stops(broker)) == 1


def test_a_stop_with_no_position_is_the_orphan_we_want_gone() -> None:
    """The mirror image: a stop with nothing behind it gets cancelled."""
    broker = PaperBroker()
    broker.place_protective_stop("ETH/USD", 0.04, 1400.0)

    assert protection.tidy_after_close(broker, "ETH/USD") == 1
    assert _open_stops(broker) == []


def test_clear_reports_how_many_it_cancelled() -> None:
    broker = PaperBroker()
    broker.place_protective_stop("ETH/USD", 0.04, 1400.0)
    broker.place_protective_stop("ETH/USD", 0.01, 1300.0)

    assert protection.clear_protective_stops(broker, "ETH/USD") == 2
    assert _open_stops(broker) == []
