"""Unit tests for the bankroll: the selection pressure on the rules.

A rule is funded in R, its round trips are booked against that bankroll, and
that bankroll decides both whether it may keep trading and how large its bet may
be. These tests pin the settlement (once per trip, a dry session only where the
rule had a shot), the death and revival, the sizing tilt, and the spawn a rule
that doubled its bankroll pays for.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_session, init_db
from app.db.models import StrategyState
from app.services import stake

_T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _memory_db() -> None:
    init_db("sqlite://")
    yield


def _trip(r: float, closed_at: datetime, strategy: str = "breakout") -> dict:
    return {
        "strategy": strategy,
        "symbol": "DOGE/USD",
        "closed_at": closed_at.isoformat(),
        "exit_reason": "protective_stop",
        "r": r,
    }


def _state(name: str = "breakout") -> StrategyState:
    session = get_session()
    row = session.get(StrategyState, name)
    session.close()
    return row


def _known(name: str = "breakout") -> None:
    """A rule the nightly review already has a row for — nobody is funded unasked."""
    existed = _state(name) is not None
    if existed:
        return
    session = get_session()
    session.add(StrategyState(name=name, enabled=1, consecutive_failures=0))
    session.commit()
    session.close()


def _settle(trips, now: datetime) -> dict[str, dict]:
    session = get_session()
    try:
        out = stake.settle(session, trips, now=now)
        session.commit()
    finally:
        session.close()
    return {entry["strategy"]: entry for entry in out}


def test_a_rule_starts_on_eight_r_and_is_alive() -> None:
    """No record, no debt: the first settlement hands out the starting bankroll."""
    _known()
    out = _settle([], _T0)

    assert out["breakout"]["stake_r"] == stake.STAKE_START_R
    assert out["breakout"]["dead"] is False
    assert _state("breakout").enabled == 1


def test_the_first_settlement_hands_out_a_clean_stake_whatever_the_record() -> None:
    """A rule is funded, not billed: the tape it ran before it had a stake is history.

    Breakout's old record was eight losses at -0.9R and change. Charging that to
    the bankroll it is handed on the night this ships would kill the rule for
    trades it was never staked for, and take crypto dark until the weekly gate
    handed it half a bankroll back.
    """
    trips = [
        _trip(-1.0, _T0 - timedelta(days=10)),
        _trip(-0.8, _T0 - timedelta(days=5)),
        _trip(-1.2, _T0 - timedelta(days=2)),
    ]

    out = _settle(trips, _T0)

    assert out["breakout"]["seeded"] is True
    assert out["breakout"]["stake_r"] == pytest.approx(stake.STAKE_START_R)
    row = _state("breakout")
    assert row.stake_at is not None  # the old trips are never booked against it


def test_a_rule_whose_old_record_spent_everything_is_still_handed_a_stake() -> None:
    trips = [_trip(-3.0, _T0 - timedelta(days=day)) for day in (9, 6, 3, 1)]

    out = _settle(trips, _T0)

    assert out["breakout"]["stake_r"] == pytest.approx(stake.STAKE_START_R)
    assert out["breakout"]["dead"] is False
    row = _state("breakout")
    assert row.enabled == 1
    assert row.died_at is None


def test_a_trip_is_booked_once_however_often_settlement_runs() -> None:
    """The nightly job re-run in the same night folds in nothing new."""
    _known()
    _settle([], _T0)
    night = _T0 + timedelta(days=1)
    _settle([_trip(2.5, night - timedelta(hours=1))], night)
    again = _settle([_trip(2.5, night - timedelta(hours=1))], night + timedelta(minutes=5))

    assert again["breakout"]["stake_r"] == pytest.approx(stake.STAKE_START_R + 2.5)


def test_a_winning_trip_credits_the_bankroll_and_resets_patience() -> None:
    _known()
    _settle([], _T0)
    session = get_session()
    row = session.get(StrategyState, "breakout")
    row.dry_sessions = 3
    session.commit()
    session.close()
    night = _T0 + timedelta(days=1)
    stake.record_shot("breakout", now=night - timedelta(hours=2))

    out = _settle([_trip(2.5, night - timedelta(hours=1))], night)

    assert out["breakout"]["stake_r"] == pytest.approx(stake.STAKE_START_R + 2.5)
    assert out["breakout"]["dry_sessions"] == 0


def test_a_session_with_a_shot_and_no_winner_is_a_dry_session() -> None:
    _known()
    _settle([], _T0)
    night = _T0 + timedelta(days=1)
    stake.record_shot("breakout", now=night - timedelta(hours=3))

    out = _settle([], night)

    assert out["breakout"]["dry_sessions"] == 1
    assert out["breakout"]["dead"] is False


def test_a_session_with_no_shot_is_not_held_against_the_rule() -> None:
    """A quiet tape is not a failure: only the opportunities it was given count."""
    _known()
    _settle([], _T0)

    out = _settle([], _T0 + timedelta(days=1))

    assert out["breakout"]["dry_sessions"] == 0


def test_patience_runs_out_and_the_rule_is_switched_off() -> None:
    _known()
    _settle([], _T0)
    night = _T0
    for _ in range(stake.PATIENCE_SESSIONS):
        night = night + timedelta(days=1)
        stake.record_shot("breakout", now=night - timedelta(hours=2))
        out = _settle([], night)

    assert out["breakout"]["dry_sessions"] == stake.PATIENCE_SESSIONS
    assert out["breakout"]["dead"] is True
    row = _state("breakout")
    assert row.enabled == 0
    assert row.died_at is not None


def test_a_spent_rule_is_off_whatever_its_switch_says() -> None:
    """`is_dead` is what the strategy agent reads: no stake, no proposal."""
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=0.0, dry_sessions=0))
    session.commit()
    session.close()

    assert stake.is_dead(_state("breakout")) is True


def test_the_bankroll_scales_the_bet_between_its_floor_and_double() -> None:
    assert stake.bankroll_factor(None) == 1.0
    assert stake.bankroll_factor(stake.STAKE_START_R) == pytest.approx(1.0)
    assert stake.bankroll_factor(stake.STAKE_START_R * 2) == pytest.approx(stake.MAX_SIZE_FACTOR)
    assert stake.bankroll_factor(stake.STAKE_START_R * 4) == pytest.approx(stake.MAX_SIZE_FACTOR)
    assert stake.bankroll_factor(0.5) == pytest.approx(stake.MIN_SIZE_FACTOR)


def test_the_tape_tilts_the_bet_and_a_broke_rule_bets_nothing() -> None:
    agrees = {"verdict": "tape agrees"}
    disagrees = {"verdict": "tape disagrees"}

    assert stake.size_factor(agrees, stake.STAKE_START_R) == pytest.approx(stake.AGREE_BOOST)
    assert stake.size_factor(disagrees, stake.STAKE_START_R) == pytest.approx(stake.DISAGREE_CUT)
    assert stake.size_factor({"verdict": "too few to say"}, stake.STAKE_START_R) == pytest.approx(1.0)
    # A doubled bankroll the tape agrees with is capped, not multiplied out.
    assert stake.size_factor(agrees, stake.STAKE_START_R * 4) == pytest.approx(stake.MAX_TOTAL_FACTOR)
    # Nothing left to stake is not a small bet.
    assert stake.size_factor(agrees, 0.0) == 0.0
    assert stake.size_factor(None, -1.0) == 0.0


def test_sizing_reads_the_bankroll_and_the_tape_together() -> None:
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=12.0, dry_sessions=1))
    session.commit()
    session.close()

    table = stake.sizing(records={"breakout": {"verdict": "tape agrees"}})

    assert table["breakout"]["factor"] == pytest.approx(stake.AGREE_BOOST * 1.5)
    assert table["breakout"]["stake_r"] == 12.0
    assert "tape agrees" in table["breakout"]["note"]
    assert "12.0R" in table["breakout"]["note"]


def test_record_shot_marks_the_rule_as_having_had_a_chance() -> None:
    stake.record_shot("breakout", now=_T0)

    row = _state("breakout")
    assert row.last_shot_at is not None
    assert row.last_shot_at.replace(tzinfo=timezone.utc) == _T0


def test_a_doubled_bankroll_funds_a_challenger_out_of_its_own_money() -> None:
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=stake.SPAWN_STAKE_R, dry_sessions=0))
    session.commit()

    funded = stake.fund_challenger(session, "breakout", {"lookback": 55})
    session.commit()
    session.close()

    assert funded is not None
    child = _state(funded["strategy"])
    assert funded["strategy"] == "breakout#2"
    assert child.parent == "breakout"
    assert child.stake_r == stake.SPAWN_COST_R
    assert child.enabled == 1
    assert '"lookback": 55' in child.params_json
    # The spawn was paid for, not granted.
    assert _state("breakout").stake_r == pytest.approx(stake.SPAWN_STAKE_R - stake.SPAWN_COST_R)


def test_a_rule_below_a_doubled_bankroll_cannot_fund_anyone() -> None:
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=stake.SPAWN_STAKE_R - 0.5))
    session.commit()

    assert stake.fund_challenger(session, "breakout", {"lookback": 55}) is None
    session.close()


def test_a_dead_rule_cannot_fund_a_challenger() -> None:
    session = get_session()
    session.add(
        StrategyState(
            name="breakout",
            enabled=1,
            stake_r=stake.SPAWN_STAKE_R,
            died_at=_T0 - timedelta(days=1),
        )
    )
    session.commit()

    assert stake.fund_challenger(session, "breakout", None) is None
    session.close()


def test_the_book_caps_the_number_of_funded_rules() -> None:
    session = get_session()
    # One short of the cap before the parent: its own spawn fills the book.
    for index in range(stake.MAX_FUNDED - 2):
        session.add(StrategyState(name=f"rule{index}", enabled=1, stake_r=stake.STAKE_START_R))
    session.add(StrategyState(name="breakout", enabled=1, stake_r=stake.SPAWN_STAKE_R))
    session.commit()
    # The first spawn fills the cap, the second is refused.
    first = stake.fund_challenger(session, "breakout", {"lookback": 20})
    second = stake.fund_challenger(session, "breakout", {"lookback": 40})
    session.close()

    assert first is not None
    assert second is None


def test_only_a_dead_rule_is_revived_and_it_comes_back_smaller() -> None:
    session = get_session()
    alive = StrategyState(name="momentum_n", enabled=1, stake_r=stake.STAKE_START_R)
    dead = StrategyState(
        name="breakout", enabled=0, stake_r=0.0, dry_sessions=4, died_at=_T0 - timedelta(days=2)
    )
    session.add_all([alive, dead])
    session.commit()

    assert stake.revive(alive, now=_T0) is False
    assert stake.revive(dead, now=_T0) is True
    session.commit()
    session.close()

    row = _state("breakout")
    assert (row.enabled, row.stake_r, row.dry_sessions, row.died_at) == (1, stake.REVIVE_R, 0, None)


def test_the_bankroll_line_says_what_is_left_and_what_was_spent() -> None:
    alive = StrategyState(name="a", enabled=1, stake_r=6.5, dry_sessions=2)
    dead = StrategyState(name="b", enabled=0, stake_r=0.0, died_at=_T0)

    assert stake.note(alive) == "bankroll 6.5R of 8 · 2/5 dry sessions"
    assert stake.note(dead) == "bankroll 0.0R of 8 — dead"

