"""The manager is what turns an open position into a booked result.

Every test here is a promise the old loop did not keep: a winner is partly
banked, a winner cannot become a loser, a target is taken, a stale idea is
closed, and a holding without a stop gets one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agents.manager import PositionManagerAgent
from app.brokers import PaperBroker
from app.db import init_db
from app.schemas.agent import Order, Side
from app.services import exit_plan
from app.services import flags as flag_store

# Captured at import, which happens before the root conftest's autouse fixture
# replaces them. The suite stubs the flag store out so no test touches the real
# SystemFlag table — but the exit contract *is* a flag row, and the manager is
# only testable if the contract it writes can be read back. This module restores
# the real store, pointed at a throwaway in-memory database.
_REAL_GET_FLAG = flag_store.get_flag
_REAL_SET_FLAG = flag_store.set_flag

ENTRY = 1463.0
STOP = 1400.0          # R = 63
TARGET = 1600.0


@pytest.fixture(autouse=True)
def _real_flags_over_an_in_memory_db(monkeypatch) -> None:
    init_db("sqlite://")
    monkeypatch.setattr(flag_store, "get_flag", _REAL_GET_FLAG)
    monkeypatch.setattr(flag_store, "set_flag", _REAL_SET_FLAG)
    yield


def _broker(qty: float = 0.04) -> PaperBroker:
    broker = PaperBroker(max_fill_per_order=1000)
    broker.place_order(Order(symbol="ETH/USD", side=Side.BUY, quantity=qty, reference_price=ENTRY))
    return broker


def _save_plan(**overrides) -> exit_plan.ExitPlan:
    fields = dict(
        symbol="ETH/USD",
        side="buy",
        entry=ENTRY,
        stop=STOP,
        target=TARGET,
        atr=(ENTRY - STOP) / 2,
        risk_per_unit=ENTRY - STOP,
        quantity=0.04,
        opened_at=datetime.now(timezone.utc).isoformat(),
    )
    fields.update(overrides)
    plan = exit_plan.ExitPlan(**fields)
    exit_plan.save(plan)
    return plan


def _held(broker: PaperBroker, symbol: str = "ETH/USD") -> float:
    for position in broker.get_positions():
        if position.symbol == symbol:
            return position.quantity
    return 0.0


def _resting_stops(broker: PaperBroker) -> list:
    return [o for o in broker.get_orders(status="open") if o.type in {"stop", "stop_limit"}]


def _resting_targets(broker: PaperBroker) -> list:
    return [o for o in broker.get_orders(status="open") if o.type == "limit"]


def test_half_is_banked_at_one_r_and_the_stop_moves_to_breakeven() -> None:
    broker = _broker()
    _save_plan()
    price = ENTRY + (ENTRY - STOP)  # +1R

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": price})

    assert [a.action for a in actions] == ["partial"]
    assert actions[0].quantity == pytest.approx(0.02)
    assert _held(broker) == pytest.approx(0.02)

    plan = exit_plan.load("ETH/USD")
    assert plan is not None
    assert plan.partial_done is True
    assert plan.stop == pytest.approx(ENTRY), "stop must be at breakeven after banking half"

    stops = _resting_stops(broker)
    assert len(stops) == 1
    assert stops[0].quantity == pytest.approx(0.02), "the stop must cover the remainder, not the old size"
    assert len(_resting_targets(broker)) == 1, "the profit leg must be re-armed for the remainder"


def test_stop_trails_behind_a_running_trade() -> None:
    broker = _broker()
    _save_plan(partial_done=True, peak=ENTRY)
    price = ENTRY + 2 * (ENTRY - STOP)  # +2R — the trail arms, target not yet hit

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": price})

    assert [a.action for a in actions] == ["trail"]
    expected = price - exit_plan.TRAIL_R_MULT * (ENTRY - STOP)
    assert actions[0].stop == pytest.approx(expected)
    assert _resting_stops(broker)[0].quantity == pytest.approx(0.04)
    assert exit_plan.load("ETH/USD").stop == pytest.approx(expected)


def test_target_closes_the_position_and_forgets_the_plan() -> None:
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET + 5})
    assert [a.action for a in actions] == ["target"]
    assert _held(broker) == 0.0
    assert exit_plan.load("ETH/USD") is None
    assert _resting_stops(broker) == [], "exit legs must not outlive the position"


def test_bad_news_closes_before_the_stop_has_to() -> None:
    """The stop bounds the loss; a name that gaps cannot be bounded by one."""
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(
        prices={"ETH/USD": 1450.0}, news_scores={"ETH/USD": -0.8}
    )
    assert [a.action for a in actions] == ["news_exit"]
    assert _held(broker) == 0.0


def test_time_stop_closes_a_stale_idea() -> None:
    broker = _broker()
    _save_plan(
        max_hold_days=5,
        opened_at=(datetime.now(timezone.utc) - timedelta(days=6)).isoformat(),
    )
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": 1460.0})
    assert [a.action for a in actions] == ["time_stop"]
    assert _held(broker) == 0.0


def test_a_price_through_the_stop_is_honoured_even_without_a_working_order() -> None:
    """If the venue never placed the stop, the manager is the stop."""
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": 1390.0})
    assert [a.action for a in actions] == ["stop_out"]
    assert _held(broker) == 0.0


def test_an_unmanaged_holding_gets_a_stop_and_a_target() -> None:
    """A manual or legacy position must not sit unmanaged."""
    broker = _broker()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})
    assert [a.action for a in actions] == ["protect"]
    plan = exit_plan.load("ETH/USD")
    assert plan is not None
    assert plan.stop < ENTRY < plan.target
    assert len(_resting_stops(broker)) == 1
    assert len(_resting_targets(broker)) == 1


def test_a_sell_can_never_exceed_the_held_quantity() -> None:
    """Reduce-only: a stale plan must not turn an exit into a short."""
    broker = _broker(qty=0.02)      # broker holds less than the plan recorded
    _save_plan(quantity=10.0)
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET + 5})
    assert actions[0].quantity == pytest.approx(0.02)
    assert _held(broker) == 0.0


def test_flat_position_is_left_alone() -> None:
    broker = PaperBroker()
    _save_plan()
    assert PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET}) == []


def test_a_plan_without_a_resting_stop_is_re_armed() -> None:
    """A record of a stop is not a stop.

    The venue can reject a placement (a sub-penny price, an outage) after the
    plan was written, leaving the position naked while every record says it is
    managed. Three live positions sat in exactly that state with no resting
    order at all.
    """
    broker = _broker()
    _save_plan()

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert [a.action for a in actions] == ["protect"]
    assert actions[0].stop == pytest.approx(STOP)
    stops = _resting_stops(broker)
    assert len(stops) == 1, "re-arming must place a stop, and only one"
    assert stops[0].quantity == pytest.approx(0.04)
    assert len(_resting_targets(broker)) == 1


def test_a_resting_stop_is_never_doubled() -> None:
    broker = _broker()
    _save_plan()
    broker.place_protective_stop("ETH/USD", 0.04, STOP)

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert actions == [], "a position that is already protected needs no action"
    assert len(_resting_stops(broker)) == 1, "two stops would sell the position twice"


def test_a_stop_that_no_longer_covers_the_position_is_replaced() -> None:
    """Coverage, not existence.

    Adding to a winner is exactly when the loop buys more, and the stop placed
    before that add covers only the shares that existed then. A manager that asks
    "is there a stop?" answers yes while the newest units are naked, so it has to
    ask "how much of the position does the stop cover?".
    """
    broker = _broker(qty=0.04)
    _save_plan(quantity=0.04)
    broker.place_protective_stop("ETH/USD", 0.01, STOP)   # three quarters uncovered

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert [a.action for a in actions] == ["protect"]
    assert "covered only" in actions[0].reason
    stops = _resting_stops(broker)
    assert len(stops) == 1, "the short stop is replaced, never added to"
    assert stops[0].quantity == pytest.approx(0.04)


def test_a_stop_within_a_hair_of_the_position_is_left_alone() -> None:
    """Venue precision truncates a quantity, leaving billionths uncovered.

    Re-arming over that would cancel and replace the stop on every single cycle.
    """
    broker = _broker(qty=0.04)
    _save_plan(quantity=0.04)
    broker.place_protective_stop("ETH/USD", 0.03999999, STOP)

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert actions == []
    assert len(_resting_stops(broker)) == 1

