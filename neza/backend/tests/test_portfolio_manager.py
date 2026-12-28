"""Portfolio manager: persisted portfolios (CRUD + CSV) and the broker key."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db import init_db
from app.services.portfolio import manager


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def test_persisted_portfolio_crud_and_csv_import() -> None:
    assert manager.create_portfolio("MyBook")["key"] == "MyBook"
    assert manager.create_portfolio("MyBook").get("error")  # duplicate rejected

    assert manager.import_csv("MyBook", "NVDA,10,100\nAMD,5,400\n")["imported"] == 2

    keys = [p["key"] for p in manager.list_portfolios()]
    assert "@broker" in keys and "MyBook" in keys

    overview = manager.persisted_overview("MyBook")
    assert overview["source"] == "manual"
    assert overview["kpis"]["positions"]["count"] == 2

    assert manager.delete_portfolio("MyBook")["deleted"] == "MyBook"
    assert manager.delete_portfolio("MyBook").get("error")  # gone now


def test_broker_key_is_not_deletable() -> None:
    assert manager.delete_portfolio("@broker").get("error")


def test_csv_rejects_bad_rows_atomically() -> None:
    manager.create_portfolio("Bad")
    # Line 2 is malformed → nothing should be imported.
    result = manager.import_csv("Bad", "NVDA,10,100\nAMZN,oops\n")
    assert "error" in result
    assert manager.persisted_overview("Bad")["kpis"]["positions"]["count"] == 0


def test_transaction_ledger_realises_fifo_pnl() -> None:
    manager.create_portfolio("Ledger")
    manager.record_transaction("Ledger", "buy", "NVDA", 10, 100)
    manager.record_transaction("Ledger", "buy", "NVDA", 10, 110)
    assert manager.record_transaction("Ledger", "sell", "NVDA", 15, 120).get("ok")

    # FIFO: 10*(120-100) + 5*(120-110) = 200 + 50.
    overview = manager.persisted_overview("Ledger")
    assert overview["kpis"]["realized_ytd"]["abs"] == pytest.approx(250.0)
    assert overview["kpis"]["positions"]["count"] == 1

    # 5 shares remain in the open lots.
    lots = manager.lots("Ledger")["lots"]
    assert sum(l["quantity"] for l in lots) == pytest.approx(5.0)

    # Oversell is rejected, not silently shorted.
    assert manager.record_transaction("Ledger", "sell", "NVDA", 999, 120).get("error")
    assert manager.record_transaction("@broker", "buy", "NVDA", 1, 100).get("error")


# --- what the risk numbers leave out ------------------------------------------

OCC = "SLV270108C00039000"


def _series(seed: int, n: int) -> pd.Series:
    rng = np.random.default_rng(seed)
    index = pd.bdate_range("2025-01-01", periods=n)
    return pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, n)), index=index)


def _holding(symbol: str, market_value: float) -> dict:
    return {"symbol": symbol, "market_value": market_value}


def _closes(monkeypatch: pytest.MonkeyPatch, series: dict[str, pd.Series]) -> None:
    monkeypatch.setattr(
        manager, "daily_closes", lambda symbols, days=None: {s: series[s] for s in symbols if s in series}
    )


def test_analyze_names_a_holding_it_could_not_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A contract three weeks from listing has too few bars for VaR — but it is
    13% of NAV, so the payload says so instead of reading as fully covered."""
    _closes(monkeypatch, {"NVDA": _series(1, 300), "SPY": _series(4, 300), OCC: _series(9, 22)})
    holdings = [_holding("NVDA", 600.0), _holding(OCC, 130.0)]

    out = manager._analyze(holdings, nav=1000.0, cash=270.0)

    assert out["empty"] is False
    assert [row["symbol"] for row in out["excluded"]] == [OCC]
    assert out["excluded"][0]["pct_of_nav"] == pytest.approx(0.13)
    assert out["excluded"][0]["reason"] == "only 22 daily bars, 40 needed"
    assert f"{OCC} (13% of NAV — only 22 daily bars, 40 needed)" in out["note"]
    # The rest of the book is still measured.
    assert out["observations"] > 40


def test_analyze_names_the_holding_even_when_nothing_is_measurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _closes(monkeypatch, {"SPY": _series(4, 300), OCC: _series(9, 22)})

    out = manager._analyze([_holding(OCC, 130.0)], nav=1000.0, cash=870.0)

    assert out["empty"] is True
    assert "No usable price history for the held symbols." in out["note"]
    assert f"{OCC} (13% of NAV" in out["note"]
    assert [row["symbol"] for row in out["excluded"]] == [OCC]


def test_analyze_reports_no_note_when_every_holding_is_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _closes(monkeypatch, {"NVDA": _series(1, 300), "SPY": _series(4, 300)})

    out = manager._analyze([_holding("NVDA", 600.0)], nav=1000.0, cash=400.0)

    assert out["excluded"] == []
    assert out["note"] is None
