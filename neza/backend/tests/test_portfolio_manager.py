"""Portfolio manager: persisted portfolios (CRUD + CSV) and the broker key."""
from __future__ import annotations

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