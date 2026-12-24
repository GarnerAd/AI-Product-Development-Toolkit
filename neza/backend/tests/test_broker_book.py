"""Unit tests for the marked-to-market broker book (no network calls)."""
from __future__ import annotations

import pytest

from app.brokers import PaperBroker
from app.brokers.base import BrokerAccount, BrokerOrder, BrokerPosition
from app.schemas.agent import Order, Side
from app.services import broker_book
from app.services.market_data.alpaca_stream import get_live_quote_cache


@pytest.fixture(autouse=True)
def _reset_cache():
    """Every test starts with an empty book cache."""
    broker_book.invalidate()
    yield
    broker_book.invalidate()


def _use_broker(monkeypatch: pytest.MonkeyPatch, broker: PaperBroker) -> PaperBroker:
    monkeypatch.setattr(broker_book, "get_broker", lambda: broker)
    return broker


def test_position_is_marked_to_live_price(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _use_broker(monkeypatch, PaperBroker(initial_cash=10_000.0))
    broker.place_order(Order(symbol="TESTLIVE", side=Side.BUY, quantity=10, reference_price=100.0))
    entry = broker.get_positions()[0].avg_entry_price

    get_live_quote_cache().update("TESTLIVE", 110.0, previous_close=100.0)

    book = broker_book.snapshot(force=True)
    pos = book["positions"][0]

    assert pos.price_source == "live"
    assert pos.last_price == pytest.approx(110.0)
    assert pos.market_value == pytest.approx(1100.0)
    assert pos.unrealized_pl == pytest.approx((110.0 - entry) * 10, abs=0.01)
    assert pos.day_change_pct == pytest.approx(10.0)

    # Every position has a live print, so equity is marked, not passed through.
    assert book["account"].source == "mtm"
    assert book["account"].equity == pytest.approx(broker.get_account().cash + 1100.0, abs=0.01)


def test_position_without_live_print_uses_broker_valuation(monkeypatch: pytest.MonkeyPatch) -> None:
    """No streamed print for the symbol: never invent a price."""
    broker = _use_broker(monkeypatch, PaperBroker(initial_cash=5_000.0))
    broker.place_order(Order(symbol="TESTSTALE", side=Side.BUY, quantity=4, reference_price=50.0))
    entry = broker.get_positions()[0].avg_entry_price

    book = broker_book.snapshot(force=True)
    pos = book["positions"][0]

    assert pos.price_source == "broker"
    assert pos.last_price == pytest.approx(entry)
    assert pos.day_change_pct is None
    assert book["account"].source == "broker"
    assert book["account"].equity == pytest.approx(broker.get_account().equity)


def test_day_pl_is_measured_against_last_equity(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=1000.0, equity=1050.0, buying_power=1000.0, last_equity=1000.0)

        def get_positions(self) -> list[BrokerPosition]:
            return []

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    account = broker_book.snapshot(force=True)["account"]

    assert account.day_pl == pytest.approx(50.0)
    assert account.day_pl_pct == pytest.approx(5.0)


def test_order_views_map_broker_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broker:
        name = "fake"

        def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
            return [
                BrokerOrder(
                    id="o1",
                    symbol="AMD",
                    side="sell",
                    quantity=0.25167,
                    filled_quantity=0.0,
                    status="canceled",
                    submitted_at="2026-12-12T10:00:00Z",
                )
            ]

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    rows = broker_book.order_views(status="all", limit=5)

    assert [r.symbol for r in rows] == ["AMD"]
    assert rows[0].status == "canceled"
    assert rows[0].source == "fake"


def test_snapshot_is_cached_until_invalidated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=100.0, equity=100.0, buying_power=100.0)

        def get_positions(self) -> list[BrokerPosition]:
            calls.append(1)
            return []

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    broker_book.snapshot(force=True)
    broker_book.snapshot()
    assert len(calls) == 1, "a second read inside the TTL must not hit the broker"

    broker_book.invalidate()
    broker_book.snapshot()
    assert len(calls) == 2, "invalidation must force a refetch"
