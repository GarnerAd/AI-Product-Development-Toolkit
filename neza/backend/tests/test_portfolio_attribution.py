"""Tests for attribution computed from the real broker book."""
from __future__ import annotations

import pytest

from app.brokers.base import BrokerUnavailable
from app.schemas.broker import AccountView, PositionView
from app.services import broker_book
from app.services.portfolio import service


def _book() -> dict:
    book = {
        "account": AccountView(
            equity=1000.0,
            cash=400.0,
            buying_power=400.0,
            mode="paper",
            broker="alpaca",
            connected=True,
        ),
        "positions": [
            PositionView(
                symbol="NVDA",
                quantity=1.0,
                avg_entry_price=100.0,
                last_price=110.0,
                market_value=110.0,
                unrealized_pl=10.0,
                unrealized_pl_pct=10.0,
                price_source="live",
            ),
            PositionView(
                symbol="BTC/USD",
                quantity=0.001,
                avg_entry_price=50000.0,
                last_price=60000.0,
                market_value=60.0,
                unrealized_pl=10.0,
                unrealized_pl_pct=20.0,
                price_source="live",
                asset_class="crypto",
            ),
        ],
    }
    # Nothing in this book has an exit working, so what is held and what is on
    # offer are the same two rows.
    book["owned"] = book["positions"]
    return book


def test_attribution_uses_the_real_book(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())

    out = service.live_attribution()

    assert out["source"] == "broker"
    assert out["nav"] == pytest.approx(1000.0)
    assert out["cash"] == pytest.approx(400.0)
    assert [h["symbol"] for h in out["holdings"]] == ["NVDA", "BTC/USD"]

    nvda = out["holdings"][0]
    # 10 of 1000 equity = 100 bps
    assert nvda["pl_bps"] == pytest.approx(100.0)
    assert nvda["weight"] == pytest.approx(0.11)


def test_crypto_lands_in_its_own_sleeve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())

    sleeves = {s["sleeve"]: s for s in service.live_attribution()["sleeves"]}

    assert set(sleeves) == {"Equities", "Crypto"}
    assert sleeves["Crypto"]["weight"] == pytest.approx(0.06)
    assert sleeves["Equities"]["weight"] == pytest.approx(0.11)


def test_empty_book_reports_no_holdings(monkeypatch: pytest.MonkeyPatch) -> None:
    book = _book()
    book["positions"] = []
    book["owned"] = []
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: book)

    out = service.live_attribution()

    assert out["source"] == "broker"
    assert out["holdings"] == []
    assert out["sleeves"] == []


def test_crypto_symbol_without_a_slash_is_still_crypto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alpaca reports "ETHUSD" — there is no slash to key off."""
    book = _book()
    book["positions"] = [
        PositionView(
            symbol="ETHUSD",
            quantity=0.018,
            avg_entry_price=1400.0,
            last_price=1463.0,
            market_value=26.9,
            unrealized_pl=1.0,
            unrealized_pl_pct=0.1,
            price_source="live",
            asset_class="crypto",
        ),
        PositionView(
            symbol="NVDA",
            quantity=1.0,
            avg_entry_price=100.0,
            last_price=110.0,
            market_value=110.0,
            unrealized_pl=10.0,
            unrealized_pl_pct=10.0,
            price_source="live",
            asset_class="us_equity",
        ),
    ]
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: book)

    sleeves = {s["sleeve"] for s in service.live_attribution()["sleeves"]}

    assert sleeves == {"Crypto", "Equities"}


def test_broker_failure_falls_back_to_the_demo_book(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(force: bool = False):
        raise BrokerUnavailable("broker down")

    monkeypatch.setattr(broker_book, "snapshot", _boom)

    out = service.live_attribution()

    assert out["source"] == "demo"
    assert out["nav"] == pytest.approx(1_000_000.0)
    assert out["holdings"], "the demo decomposition should still render"
