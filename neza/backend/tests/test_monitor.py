"""MonitorAgent must report the broker's real book, not a placeholder."""
from __future__ import annotations

import pytest

from app.agents.monitor import MonitorAgent
from app.brokers.base import BrokerOrder, BrokerPosition, BrokerUnavailable
from app.schemas.agent import PortfolioSnapshot, Position


def _portfolio(*positions: Position) -> PortfolioSnapshot:
    return PortfolioSnapshot(nav=1000.0, positions=list(positions))


def _stop(order_id: str = "stop-1") -> BrokerOrder:
    return BrokerOrder(
        id=order_id,
        symbol="ETHUSD",
        side="sell",
        quantity=0.0366,
        type="stop_limit",
        time_in_force="gtc",
        status="new",
    )


class FakeBroker:
    name = "fake"

    def __init__(self, orders=None, positions=None, offline: bool = False) -> None:
        self.orders = orders or []
        self.positions = positions or []
        self.offline = offline

    def get_orders(self, status: str = "all", limit: int = 50):
        if self.offline:
            raise BrokerUnavailable("offline")
        return self.orders

    def get_positions(self):
        if self.offline:
            raise BrokerUnavailable("offline")
        return self.positions


def test_working_orders_are_counted() -> None:
    """Regression: the summary hardcoded 0 even with a protective stop resting."""
    broker = FakeBroker(orders=[_stop()])
    summary = MonitorAgent(broker=broker).monitor(_portfolio())

    assert summary.open_orders == 1


def test_matching_book_reports_no_drift() -> None:
    broker = FakeBroker(
        positions=[BrokerPosition(symbol="ETHUSD", quantity=0.0366, avg_entry_price=1477.0, market_value=54.0)]
    )
    summary = MonitorAgent(broker=broker).monitor(
        _portfolio(Position(symbol="ETH/USD", sector="crypto", quantity=0.0366, price=1477.0))
    )

    assert summary.drift == pytest.approx(0.0, abs=1e-9)
    assert "no drift" in summary.note


def test_drift_is_reported_against_the_broker() -> None:
    broker = FakeBroker(
        positions=[BrokerPosition(symbol="ETHUSD", quantity=0.05, avg_entry_price=1477.0, market_value=74.0)]
    )
    summary = MonitorAgent(broker=broker).monitor(
        _portfolio(Position(symbol="ETH/USD", sector="crypto", quantity=0.02, price=1477.0))
    )

    assert summary.drift == pytest.approx(0.03)
    assert "drift" in summary.note


def test_a_symbol_only_the_broker_holds_is_drift() -> None:
    broker = FakeBroker(
        positions=[BrokerPosition(symbol="NVDA", quantity=0.8, avg_entry_price=120.0, market_value=103.0)]
    )
    summary = MonitorAgent(broker=broker).monitor(_portfolio())

    assert summary.drift == pytest.approx(0.8)


def test_offline_broker_is_stated_not_hidden() -> None:
    """An unreadable broker must say so — never claim '0 orders, no drift'."""
    summary = MonitorAgent(broker=FakeBroker(offline=True)).monitor(_portfolio())

    assert summary.open_orders == 0
    assert "unavailable" in summary.note
    assert "no drift" not in summary.note
