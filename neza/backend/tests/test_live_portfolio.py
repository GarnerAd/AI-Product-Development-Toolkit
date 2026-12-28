"""The live portfolio must use the same symbol convention as proposals."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from app.agents import orchestrator
from app.agents.orchestrator import live_portfolio
from app.brokers.base import BrokerOrder
from app.schemas.broker import AccountView, PositionView
from app.services import broker_book, flags
from app.services.market_data import bars


def _book() -> dict:
    book = {
        "account": AccountView(
            equity=889.75,
            cash=653.49,
            buying_power=653.49,
            mode="paper",
            broker="alpaca",
            connected=True,
            day_pl=-0.5,
        ),
        "positions": [
            PositionView(
                symbol="ETHUSD",
                quantity=0.018354,
                avg_entry_price=1463.13,
                last_price=1466.0,
                market_value=26.9,
                unrealized_pl=0.05,
                unrealized_pl_pct=0.2,
                price_source="live",
                asset_class="crypto",
            ),
            PositionView(
                symbol="NVDA",
                quantity=0.811826,
                avg_entry_price=139.15,
                last_price=127.97,
                market_value=103.89,
                unrealized_pl=-9.08,
                unrealized_pl_pct=-8.03,
                price_source="live",
                asset_class="us_equity",
            ),
        ],
    }
    # Nothing in this book has an exit working, so what is held and what is on
    # offer are the same two rows.
    book["owned"] = book["positions"]
    return book


def test_positions_use_the_market_data_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: an unconverted "ETHUSD" reads as "not held" to the veto."""
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())
    monkeypatch.setattr(broker_book, "order_views", lambda status="all", limit=50: [])

    portfolio = live_portfolio()

    symbols = {p.symbol for p in portfolio.positions}
    assert "ETH/USD" in symbols
    assert "ETHUSD" not in symbols


def test_held_crypto_carries_its_sector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())
    monkeypatch.setattr(broker_book, "order_views", lambda status="all", limit=50: [])

    portfolio = live_portfolio()
    eth = next(p for p in portfolio.positions if p.symbol == "ETH/USD")

    assert eth.sector == "Crypto"
    assert eth.quantity == pytest.approx(0.018354)


def test_trades_today_counts_fills_not_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelled and rejected orders are not trades; counting them burned the cap."""
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    orders = [
        BrokerOrder(
            id="filled",
            symbol="JNJ",
            side="buy",
            quantity=0.2,
            filled_quantity=0.2,
            status="filled",
            submitted_at=f"{today}T14:00:00Z",
        ),
        BrokerOrder(
            id="cancelled",
            symbol="KO",
            side="sell",
            quantity=1.0,
            filled_quantity=0.0,
            status="canceled",
            submitted_at=f"{today}T09:21:00Z",
        ),
    ]
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())
    monkeypatch.setattr(broker_book, "order_views", lambda status="all", limit=50: orders)

    assert live_portfolio().trades_today == 1


def test_drawdown_is_measured_from_the_persisted_peak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book())
    monkeypatch.setattr(broker_book, "order_views", lambda status="all", limit=50: [])
    # Peak was 1000 once; the book is now 889.75.
    monkeypatch.setattr(orchestrator, "_track_peak_equity", lambda equity: 1000.0)

    portfolio = live_portfolio()

    assert portfolio.drawdown == pytest.approx(889.75 / 1000.0 - 1.0, abs=1e-4)


def test_peak_is_seeded_on_first_observation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without seeding, the flag is never written and the halt stays inert."""
    store: dict[str, str] = {}
    monkeypatch.setattr(flags, "get_flag", lambda name: store.get(name))
    monkeypatch.setattr(flags, "set_flag", lambda name, value: store.__setitem__(name, value))

    assert orchestrator._track_peak_equity(889.75) == pytest.approx(889.75)
    assert store["equity_high_water"] == "889.75"


def test_peak_only_moves_up(monkeypatch: pytest.MonkeyPatch) -> None:
    store = {"equity_high_water": "1000.0"}
    monkeypatch.setattr(flags, "get_flag", lambda name: store.get(name))
    monkeypatch.setattr(flags, "set_flag", lambda name, value: store.__setitem__(name, value))

    assert orchestrator._track_peak_equity(900.0) == pytest.approx(1000.0)
    assert store["equity_high_water"] == "1000.0"
    assert orchestrator._track_peak_equity(1100.0) == pytest.approx(1100.0)
    assert store["equity_high_water"] == "1100.00"


def test_live_market_uses_real_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """A constant here made the risk gate's liquidity screen unreachable."""
    frame = pd.DataFrame(
        {"close": [10.0] * 20, "volume": [2_000.0] * 20},
        index=pd.bdate_range("2025-01-01", periods=20),
    )
    monkeypatch.setattr(bars, "frames_for", lambda symbols, days=None: {s: frame for s in symbols})
    monkeypatch.setattr(
        orchestrator._universe, "close_series", lambda sym, *a, **k: pd.Series([10.0] * 20)
    )

    market = orchestrator.live_market(market_open=True)

    assert market.quotes["AAPL"]["avg_volume"] == 2_000
