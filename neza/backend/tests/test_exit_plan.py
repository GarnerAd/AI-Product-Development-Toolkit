"""The exit plan defines R, so the manager's whole vocabulary depends on it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import init_db
from app.services import exit_plan


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def _plan(entry: float = 100.0, stop: float = 96.0, target: float = 110.0, side: str = "buy") -> exit_plan.ExitPlan:
    return exit_plan.ExitPlan(
        symbol="TEST/USD",
        side=side,
        entry=entry,
        stop=stop,
        target=target,
        atr=(entry - stop) / 2.0,
        risk_per_unit=abs(entry - stop),
        quantity=10.0,
        opened_at=datetime.now(timezone.utc).isoformat(),
    )


def test_a_repeated_note_does_not_flood_the_audit_trail() -> None:
    """The trail is eight lines; a note that repeats must not push the rest out.

    A fractional equity gets a `day` stop because Alpaca refuses GTC for one, so
    the venue drops it overnight and the manager re-arms it every tick. Each
    re-arm wrote the same sentence and all eight lines became that sentence.
    """
    plan = _plan()

    for _ in range(6):
        exit_plan.record(plan, "no stop at the venue; re-armed at 96")

    assert len(plan.history) == 1

    exit_plan.record(plan, "trailed stop to 98")
    assert len(plan.history) == 2
    assert plan.history[-1].endswith("trailed stop to 98")


def test_distinct_notes_are_still_kept_newest_last_and_bounded() -> None:
    plan = _plan()

    for step in range(12):
        exit_plan.record(plan, f"step {step}")

    assert len(plan.history) == 8
    assert plan.history[-1].endswith("step 11")
    assert plan.history[0].endswith("step 4")


def test_r_multiple_measures_against_the_stop_distance() -> None:
    plan = _plan(entry=100.0, stop=96.0)
    assert plan.r_multiple(100.0) == pytest.approx(0.0)
    assert plan.r_multiple(104.0) == pytest.approx(1.0)
    assert plan.r_multiple(92.0) == pytest.approx(-2.0)


def test_stop_stays_put_below_one_r() -> None:
    plan = _plan()
    assert plan.stop_for(101.0) == pytest.approx(96.0)


def test_stop_moves_to_breakeven_at_one_r() -> None:
    """A winner that turns into a loser is the expensive case; 1R fixes it."""
    plan = _plan()
    assert plan.stop_for(104.0) == pytest.approx(100.0)


def test_stop_trails_one_and_a_half_r_behind_the_peak_at_two_r() -> None:
    plan = _plan(entry=100.0, stop=96.0)
    plan.peak = 110.0
    # r=2.5 at 110; trail = 110 - 1.5*4 = 104
    assert plan.r_multiple(110.0) == pytest.approx(2.5)
    assert plan.stop_for(110.0) == pytest.approx(104.0)


def test_a_stop_never_loosens() -> None:
    """Once ratcheted up, a pullback must not widen the stop back out."""
    plan = _plan()
    plan.stop = 104.0           # already trailed
    assert plan.stop_for(105.0) == pytest.approx(104.0)


def test_target_hit_both_directions() -> None:
    assert _plan().target_hit(110.1) is True
    assert _plan().target_hit(109.0) is False
    short = _plan(entry=100.0, stop=104.0, target=90.0, side="sell")
    assert short.target_hit(89.9) is True
    assert short.target_hit(95.0) is False


def test_time_stop_uses_the_decision_holding_period() -> None:
    plan = _plan()
    plan.max_hold_days = 5
    plan.opened_at = (datetime.now(timezone.utc) - timedelta(days=6)).isoformat()
    assert plan.time_stop_hit() is True
    plan.opened_at = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert plan.time_stop_hit() is False


def test_partial_is_half_and_only_once() -> None:
    plan = _plan()
    assert plan.partial_quantity(10.0) == pytest.approx(5.0)
    plan.partial_done = True
    assert plan.partial_quantity(10.0) == 0.0


def test_build_never_risks_more_than_the_budget() -> None:
    """Risk-first sizing: a stop-out costs at most the per-trade budget.

    For a quiet name the 2 ATR stop is so close that the risk budget alone
    would buy a huge notional, so the per-name ceiling binds first and the trade
    risks *less* than budgeted. Both bounds matter; neither may be exceeded.
    """
    plan = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=1.0)
    assert plan is not None
    risk = plan.quantity * plan.risk_per_unit
    assert risk <= 1_000_000.0 * exit_plan.RISK_PER_TRADE + 1e-6
    assert plan.quantity * plan.entry <= 1_000_000.0 * exit_plan.MAX_NOTIONAL_PCT + 1e-6
    assert plan.stop < 100.0 < plan.target
    assert plan.target - plan.entry == pytest.approx(2.5 * plan.risk_per_unit, abs=1e-3)


def test_a_wide_stop_buys_a_smaller_position() -> None:
    """Same NAV, same confidence: the wider the stop, the fewer units bought."""
    narrow = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=0.6)
    wide = exit_plan.build(symbol="ETH/USD", price=100.0, nav=1_000_000.0, confidence=0.6)
    assert narrow is not None and wide is not None
    assert wide.risk_per_unit > narrow.risk_per_unit
    assert wide.quantity < narrow.quantity


def test_lower_confidence_risks_less() -> None:
    high = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=1.0)
    low = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=0.0)
    assert high is not None and low is not None
    assert low.quantity < high.quantity


def test_crypto_notional_is_halved() -> None:
    """Same signal, thinner evidence and fatter tails: half the exposure."""
    equity = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=1.0)
    crypto = exit_plan.build(symbol="ETH/USD", price=100.0, nav=1_000_000.0, confidence=1.0)
    assert equity is not None and crypto is not None
    assert crypto.quantity * 100.0 <= 1_000_000.0 * exit_plan.MAX_NOTIONAL_PCT * 0.5 + 1e-6


def test_the_rules_own_stake_scales_the_position() -> None:
    """A rule that has earned its size bets more; one with nothing left bets nothing."""
    par = exit_plan.build(symbol="KO", price=100.0, nav=1_000_000.0, confidence=0.6)
    rich = exit_plan.build(
        symbol="KO", price=100.0, nav=1_000_000.0, confidence=0.6, size_factor=2.0
    )
    broke = exit_plan.build(
        symbol="KO", price=100.0, nav=1_000_000.0, confidence=0.6, size_factor=0.0
    )
    assert par is not None and rich is not None
    assert rich.quantity == pytest.approx(par.quantity * 2.0, rel=1e-3)
    assert broke is None  # nothing left to stake is not a small bet


def test_the_stake_tilt_cannot_outrun_the_per_name_ceiling() -> None:
    """The cap carries the tilt, as confidence does, so the budget still binds."""
    plan = exit_plan.build(
        symbol="KO", price=100.0, nav=1_000_000.0, confidence=1.0, size_factor=2.0
    )
    assert plan is not None
    assert plan.quantity * plan.entry <= 1_000_000.0 * exit_plan.MAX_NOTIONAL_PCT * 2.0 + 1e-6