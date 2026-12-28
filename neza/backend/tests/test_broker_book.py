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


def test_dust_and_empty_rows_never_reach_the_book(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sold-out crypto pair leaves 7e-09 behind and the venue calls it a position.

    BTCUSD 7e-09, ETHUSD 0.0 and SOLUSD 9e-09 were all rows of the Positions
    table. The venue truncates qty to eight decimals, so every one of them
    cannot be sold — the CLOSE button on those rows answered 502 — and none of
    them is worth a hundredth of a cent.
    """

    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=100.0, equity=100.0, buying_power=100.0)

        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(
                    symbol="BTCUSD", quantity=7e-09, avg_entry_price=90_000.0,
                    market_value=0.0, asset_class="crypto",
                ),
                BrokerPosition(
                    symbol="ETHUSD", quantity=0.0, avg_entry_price=3_000.0,
                    market_value=0.0, asset_class="crypto",
                ),
                BrokerPosition(
                    symbol="SOLUSD", quantity=9e-09, avg_entry_price=150.0,
                    market_value=0.0, asset_class="crypto",
                ),
            ]

        def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
            return []

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    book = broker_book.snapshot(force=True)

    assert book["positions"] == []
    assert book["owned"] == [], "dust is not a holding either"


def test_a_position_with_a_working_sell_is_off_the_list_but_still_owned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The four equity closes that rested from Friday night until Monday's open.

    Alpaca accepted the sells after hours and held the shares for them, so the
    positions stayed on the screen for the whole weekend with a CLOSE button on
    each, and every press was answered 403. The row goes the moment the order
    covers it; the value stays in `owned` because no cash has moved yet.
    """

    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=1_000.0, equity=1_100.0, buying_power=1_000.0)

        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(symbol="AMD", quantity=0.25167, avg_entry_price=250.0, market_value=62.92),
                BrokerPosition(symbol="KO", quantity=10.0, avg_entry_price=60.0, market_value=600.0),
            ]

        def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
            return [
                BrokerOrder(
                    id="o1", symbol="AMD", side="sell", quantity=0.25167, type="market", status="new"
                ),
                # A resting take-profit covers nothing: it leaves the downside open.
                BrokerOrder(
                    id="o2", symbol="KO", side="sell", quantity=10.0, type="limit", status="new"
                ),
            ]

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    book = broker_book.snapshot(force=True)

    assert [p.symbol for p in book["positions"]] == ["KO"]
    assert [p.symbol for p in book["owned"]] == ["AMD", "KO"]
    assert book["account"].positions_value == pytest.approx(662.92)


def test_a_partial_close_leaves_the_position_on_offer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The venue covered to six places what we asked to the eighth: not covered."""

    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=1_000.0, equity=1_000.0, buying_power=1_000.0)

        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(symbol="AMD", quantity=0.25167, avg_entry_price=250.0, market_value=62.92)
            ]

        def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
            return [
                BrokerOrder(
                    id="o1", symbol="AMD", side="sell", quantity=0.15, type="market", status="new"
                )
            ]

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    book = broker_book.snapshot(force=True)

    assert [p.symbol for p in book["positions"]] == ["AMD"]


def test_an_unreadable_order_list_hides_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """An order list we could not read is not an exit; the row stays."""

    class _Broker:
        name = "fake"

        def get_account(self) -> BrokerAccount:
            return BrokerAccount(cash=1_000.0, equity=1_000.0, buying_power=1_000.0)

        def get_positions(self) -> list[BrokerPosition]:
            return [
                BrokerPosition(symbol="AMD", quantity=0.25167, avg_entry_price=250.0, market_value=62.92)
            ]

        def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
            raise RuntimeError("orders endpoint 500")

    monkeypatch.setattr(broker_book, "get_broker", lambda: _Broker())

    book = broker_book.snapshot(force=True)

    assert [p.symbol for p in book["positions"]] == ["AMD"]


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
