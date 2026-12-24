"""The exit plan is a ledger of what a position is risking, not a form to refill.

Every entry used to overwrite it. A position built from several adds therefore
recorded the *last* add's price as its entry — so a trade scaled into over a
rising market reported 0R at the moment it was really +2R — and forgot the stop
the original risk was sized against. The live account showed it plainly: six
ETH/USD buys totalling 0.151457 against a plan that claimed 0.02933663 at the
last fill price.

These tests pin the ledger: an add blends the cost basis and keeps the contract,
a reversal starts a fresh one, and the audit trail is never erased.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agents.orchestrator import Orchestrator
from app.db import init_db
from app.schemas.agent import Side
from app.services import exit_plan
from app.services import flags as flag_store

# Captured at import, before the root conftest's autouse fixture replaces them.
# The suite stubs the flag store out so no test touches the real SystemFlag
# table, but an exit plan *is* a flag row — the ledger is only testable against
# the real store, pointed at a throwaway in-memory database.
_REAL_GET_FLAG = flag_store.get_flag
_REAL_SET_FLAG = flag_store.set_flag


@pytest.fixture(autouse=True)
def _real_flags_over_an_in_memory_db(monkeypatch) -> None:
    init_db("sqlite://")
    monkeypatch.setattr(flag_store, "get_flag", _REAL_GET_FLAG)
    monkeypatch.setattr(flag_store, "set_flag", _REAL_SET_FLAG)
    yield


def _decision(price: float, stop: float, target: float, quantity: float = 1.0, side=Side.BUY):
    return SimpleNamespace(
        symbol="ETH/USD",
        side=side,
        price=price,
        stop_loss=stop,
        target=target,
        atr=10.0,
        risk_per_unit=abs(price - stop),
        quantity=quantity,
        max_hold_days=30,
        strategy_id="breakout",
        news_score=None,
    )


def _fill(price: float, quantity: float):
    return SimpleNamespace(fill_price=price, quantity=quantity)


def test_the_first_entry_writes_the_contract() -> None:
    Orchestrator._save_plan(_decision(100.0, 90.0, 125.0, 2.0), _fill(100.0, 2.0))

    plan = exit_plan.load("ETH/USD")
    assert plan is not None
    assert plan.entry == pytest.approx(100.0)
    assert plan.stop == pytest.approx(90.0)
    assert plan.target == pytest.approx(125.0)
    assert plan.quantity == pytest.approx(2.0)
    assert any("opened 2 at 100" in note for note in plan.history)


def test_list_plans_returns_every_stored_contract() -> None:
    """The dashboard reads all plans at once to overlay stop/target levels."""
    Orchestrator._save_plan(_decision(100.0, 90.0, 125.0, 2.0), _fill(100.0, 2.0))

    plans = exit_plan.list_plans()

    assert len(plans) == 1
    only = plans[0]
    assert only["symbol"] == "ETH/USD"
    assert only["stop"] == pytest.approx(90.0)
    assert only["target"] == pytest.approx(125.0)
    assert only["entry"] == pytest.approx(100.0)

    exit_plan.clear("ETH/USD")
    assert exit_plan.list_plans() == []


def test_a_second_buy_blends_the_entry_instead_of_resetting_it() -> None:
    Orchestrator._save_plan(_decision(100.0, 90.0, 125.0, 2.0), _fill(100.0, 2.0))
    Orchestrator._save_plan(_decision(110.0, 99.0, 137.5, 2.0), _fill(110.0, 2.0))

    plan = exit_plan.load("ETH/USD")
    assert plan.entry == pytest.approx(105.0), "the entry is the cost basis of both buys"
    assert plan.quantity == pytest.approx(4.0), "the plan describes the position, not one fill"
    assert plan.stop == pytest.approx(90.0), "the stop the risk was sized against survives"
    assert plan.risk_per_unit == pytest.approx(10.0), "R is still one original stop distance"
    assert plan.r_multiple(110.0) == pytest.approx(0.5), "R is measured from the blended entry"
    assert any("opened" in note for note in plan.history), "the audit trail is not erased"
    assert any("added 2 at 110" in note for note in plan.history)


def test_a_reversal_starts_a_fresh_contract() -> None:
    Orchestrator._save_plan(_decision(100.0, 90.0, 125.0, 2.0), _fill(100.0, 2.0))
    Orchestrator._save_plan(
        _decision(100.0, 110.0, 75.0, 3.0, side=Side.SELL), _fill(100.0, 3.0)
    )

    plan = exit_plan.load("ETH/USD")
    assert plan.side == "sell", "an opposite position is a new trade, not an add"
    assert plan.stop == pytest.approx(110.0)
    assert plan.quantity == pytest.approx(3.0)


def test_an_accepted_but_unfilled_order_still_records_the_intended_size() -> None:
    """A queued order has no fill quantity yet; the decision's size is the plan."""
    Orchestrator._save_plan(_decision(100.0, 90.0, 125.0, 2.5), _fill(0.0, 0.0))

    plan = exit_plan.load("ETH/USD")
    assert plan.quantity == pytest.approx(2.5)
