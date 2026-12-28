"""Per-trade P&L: FIFO matching, dust rejection, and both ledger sources."""
from __future__ import annotations

import datetime as dt

import pytest

from app.db import init_db
from app.services.portfolio import manager, trade_pl


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def _fill(ts: str, side: str, qty: float, price: float, symbol: str = "NVDA") -> dict:
    return {
        "ts": dt.datetime.fromisoformat(ts).replace(tzinfo=dt.timezone.utc),
        "symbol": symbol,
        "side": side,
        "quantity": qty,
        "price": price,
        "order_id": None,
    }


def test_fifo_round_trip_reports_profit_and_loss_per_sell() -> None:
    fills = [
        _fill("2026-12-01T10:00:00", "buy", 10, 100),
        _fill("2026-12-02T10:00:00", "buy", 10, 110),
        _fill("2026-12-03T10:00:00", "sell", 15, 120),  # 10×(120−100) + 5×(120−110) = +250
        _fill("2026-12-04T10:00:00", "sell", 5, 90),    # 5×(90−110) = −100
    ]

    closed, leftover = trade_pl.fifo_closed(fills)

    assert [row["symbol"] for row in closed] == ["NVDA", "NVDA"]
    assert closed[0]["pnl"] == pytest.approx(250.0)
    assert closed[0]["entry_price"] == pytest.approx((10 * 100 + 5 * 110) / 15, rel=1e-4)
    assert closed[0]["pnl_pct"] == pytest.approx(250 / 1550 * 100, abs=0.01)
    assert closed[0]["holding_days"] == pytest.approx(2.0)
    assert closed[1]["pnl"] == pytest.approx(-100.0)
    assert closed[1]["entry_price"] == pytest.approx(110.0)
    assert leftover == {}, "every lot was sold, nothing should stay open"


def test_partial_close_leaves_the_rest_of_the_lot_open() -> None:
    fills = [
        _fill("2026-12-01T10:00:00", "buy", 10, 100),
        _fill("2026-12-02T10:00:00", "sell", 4, 120),
    ]

    closed, leftover = trade_pl.fifo_closed(fills)

    assert closed[0]["pnl"] == pytest.approx(80.0)
    assert closed[0]["matched_quantity"] == pytest.approx(4.0)
    assert sum(lot["quantity"] for lot in leftover["NVDA"]) == pytest.approx(6.0)


def test_dust_fills_are_not_trades() -> None:
    """Alpaca leaves ~1e-8 of a coin behind; that fill is not a trade."""
    fills = [
        _fill("2026-12-01T10:00:00", "buy", 0.001, 1000, "ETH/USD"),
        _fill("2026-12-01T11:00:00", "sell", 7e-09, 1000, "ETH/USD"),  # $0.000007
        _fill("2026-12-02T10:00:00", "sell", 0.001, 1100, "ETH/USD"),
    ]

    closed, _ = trade_pl.fifo_closed(fills)

    assert len(closed) == 1
    assert closed[0]["pnl"] == pytest.approx(0.1)


def test_sell_without_a_cost_lot_is_flagged_not_guessed() -> None:
    closed, _ = trade_pl.fifo_closed([_fill("2026-12-01T10:00:00", "sell", 5, 100)])

    assert closed[0]["pnl"] is None
    assert closed[0]["pnl_pct"] is None
    assert closed[0]["entry_price"] is None
    assert closed[0]["matched_quantity"] == 0.0
    assert closed[0]["basis_missing"] is True


def test_summary_splits_profit_from_loss() -> None:
    rows = [
        {"symbol": "AAA", "pnl": 30.0},
        {"symbol": "BBB", "pnl": 10.0},
        {"symbol": "CCC", "pnl": -20.0},
        {"symbol": "DDD", "pnl": None},
    ]

    summary = trade_pl.summarize(rows, [{"unrealized": 5.0}, {"unrealized": -2.0}])

    assert summary["realized_profit"] == 40.0
    assert summary["realized_loss"] == -20.0
    assert summary["realized_total"] == 20.0
    assert summary["closed_count"] == 3
    assert summary["unmatched_count"] == 1
    assert summary["winners"] == 2 and summary["losers"] == 1
    assert summary["win_rate"] == pytest.approx(2 / 3, rel=1e-3)
    assert summary["avg_win"] == 20.0 and summary["avg_loss"] == -20.0
    assert summary["profit_factor"] == 2.0
    assert summary["unrealized_total"] == 3.0
    assert summary["best_symbol"] == "AAA" and summary["worst_symbol"] == "CCC"


def test_manual_ledger_closed_trades_show_win_and_loss() -> None:
    manager.create_portfolio("Ledger")
    manager.record_transaction("Ledger", "buy", "NVDA", 10, 100)
    manager.record_transaction("Ledger", "buy", "NVDA", 10, 110)
    manager.record_transaction("Ledger", "sell", "NVDA", 15, 120)
    manager.record_transaction("Ledger", "buy", "AMD", 2, 400)
    manager.record_transaction("Ledger", "sell", "AMD", 2, 380)

    result = trade_pl.trade_pl("Ledger")

    assert result["source"] == "manual"
    assert [row["symbol"] for row in result["closed"]] == ["AMD", "NVDA"]  # newest first
    assert result["closed"][1]["pnl"] == pytest.approx(250.0)
    assert result["closed"][0]["pnl"] == pytest.approx(-40.0)
    assert result["summary"]["realized_profit"] == pytest.approx(250.0)
    assert result["summary"]["realized_loss"] == pytest.approx(-40.0)
    assert result["summary"]["realized_total"] == pytest.approx(210.0)
    # The 5 shares left over are an open trade, not a realised win.
    assert [row["symbol"] for row in result["open"]] == ["NVDA"]
    assert result["open"][0]["quantity"] == pytest.approx(5.0)
    assert result["open"][0]["entry_price"] == pytest.approx(110.0)


def test_broker_orders_match_fifo_and_open_positions_stay_unrealised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.broker import OrderView, PositionView
    from app.services import broker_book

    orders = [
        OrderView(id="o1", symbol="NVDA", side="buy", quantity=2, filled_quantity=2, status="filled", filled_avg_price=100.0, filled_at="2026-12-01T10:00:00Z"),
        OrderView(id="o2", symbol="NVDA", side="sell", quantity=1, filled_quantity=1, status="filled", filled_avg_price=120.0, filled_at="2026-12-02T10:00:00Z"),
        OrderView(id="o3", symbol="NVDA", side="sell", quantity=1, filled_quantity=1, status="filled", filled_avg_price=90.0, filled_at="2026-12-03T10:00:00Z"),
        OrderView(id="o4", symbol="NVDA", side="sell", quantity=0.5, filled_quantity=0.5, status="filled", filled_avg_price=95.0, filled_at="2026-12-04T10:00:00Z"),
        OrderView(id="o5", symbol="NVDA", side="sell", quantity=1, filled_quantity=0, status="canceled"),
    ]
    positions = [
        PositionView(symbol="AMD", quantity=1, avg_entry_price=100.0, last_price=110.0, market_value=110.0, unrealized_pl=10.0, unrealized_pl_pct=10.0)
    ]
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: {"account": None, "positions": positions, "owned": positions},
    )
    monkeypatch.setattr(broker_book, "order_views", lambda status="all", limit=50: orders)

    result = trade_pl.trade_pl("@broker")

    assert result["source"] == "broker"
    assert result["fills_used"] == 4, "the canceled order is not a fill"
    assert result["summary"]["realized_profit"] == pytest.approx(20.0)
    assert result["summary"]["realized_loss"] == pytest.approx(-10.0)
    assert result["summary"]["realized_total"] == pytest.approx(10.0)
    # The last sell had no cost lot left → flagged, never guessed.
    assert result["closed"][0]["basis_missing"] is True
    assert result["closed"][0]["pnl"] is None
    assert result["summary"]["unmatched_count"] == 1
    assert "no matching buy" in (result["note"] or "")
    assert result["open"][0]["symbol"] == "AMD"
    assert result["open"][0]["unrealized"] == pytest.approx(10.0)

