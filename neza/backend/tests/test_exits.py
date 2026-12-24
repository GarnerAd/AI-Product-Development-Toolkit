"""Protective-stop fills must reach the trade log, exactly once."""
from __future__ import annotations

import pytest

from app.brokers.base import BrokerOrder, BrokerUnavailable
from app.services import exits


class _Broker:
    def __init__(self, orders: list[BrokerOrder]) -> None:
        self._orders = orders
        self.asked: list[str] = []

    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        self.asked.append(status)
        return self._orders


class _FailingBroker:
    def get_orders(self, status: str = "all", limit: int = 50):
        raise BrokerUnavailable("offline")


def _order(**overrides) -> BrokerOrder:
    base = {
        "id": "o1",
        "symbol": "ETH/USD",
        "side": "sell",
        "quantity": 0.018354,
        "filled_quantity": 0.018354,
        "type": "stop_limit",
        "time_in_force": "gtc",
        "status": "filled",
        "filled_avg_price": 1385.0,
        "submitted_at": "2026-12-12T10:00:00Z",
        "filled_at": "2026-12-12T10:00:01Z",
    }
    base.update(overrides)
    return BrokerOrder(**base)


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch) -> dict:
    written: list[str] = []
    flags: dict[str, str] = {}

    def _write(order) -> bool:
        written.append(order.id)
        return True

    monkeypatch.setattr(exits, "_write_trade", _write)
    monkeypatch.setattr(exits, "get_flag", lambda name: flags.get(name))
    monkeypatch.setattr(exits, "set_flag", lambda name, value: flags.__setitem__(name, value))
    return {"written": written, "flags": flags}


def test_books_a_filled_stop_once(stores: dict) -> None:
    broker = _Broker([_order()])

    assert exits.record_stop_exits(broker) == 1
    assert stores["written"] == ["o1"]
    assert stores["flags"] == {"exit_recorded:o1": "1"}

    # Reconciliation runs every loop; the same fill must not be booked twice.
    assert exits.record_stop_exits(broker) == 0
    assert stores["written"] == ["o1"]


def test_ignores_unfilled_and_non_stop_orders(stores: dict) -> None:
    broker = _Broker(
        [
            _order(id="unfilled", filled_quantity=0.0, status="canceled"),
            _order(id="entry", type="market", side="buy"),
        ]
    )

    assert exits.record_stop_exits(broker) == 0
    assert stores["written"] == []


def test_queries_only_closed_orders(stores: dict) -> None:
    broker = _Broker([_order()])

    exits.record_stop_exits(broker)

    assert broker.asked == ["closed"]


def test_broker_unavailable_is_not_fatal(stores: dict) -> None:
    assert exits.record_stop_exits(_FailingBroker()) == 0
    assert stores["written"] == []
