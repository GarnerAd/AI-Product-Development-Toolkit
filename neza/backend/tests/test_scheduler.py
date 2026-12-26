"""The scheduler must fire on New York time, not the host's clock."""
from __future__ import annotations

import pytest

from app.scheduler.scheduler import Scheduler


def _jobs():
    scheduler = Scheduler()
    scheduler.start()
    try:
        return list(scheduler._scheduler.get_jobs())
    finally:
        scheduler.shutdown()


def test_every_job_is_pinned_to_new_york_time() -> None:
    """Regression: a CronTrigger with no timezone uses the machine's local zone.

    This host runs on GMT, so an unpinned trigger scheduled "09:30" for 04:30 in
    New York — five hours before the open, and silently rejected every day.
    """
    jobs = _jobs()

    assert jobs, "no jobs were registered"
    for job in jobs:
        assert str(job.next_run_time.tzinfo) == "America/New_York", job.func_ref


def test_market_open_fires_at_0930_eastern() -> None:
    opens = [j for j in _jobs() if j.func_ref.endswith("job_market_open")]

    assert len(opens) == 1
    next_run = opens[0].next_run_time
    assert (next_run.hour, next_run.minute) == (9, 30)


def test_a_recurring_loop_tick_is_registered() -> None:
    """The bot has to keep looking, not just at three fixed times of day.

    Without the recurring tick a position could reach its target at 10:15 and
    give the whole move back by the next scheduled look at 16:05.
    """
    ticks = [j for j in _jobs() if j.func_ref.endswith("job_loop_tick")]

    assert len(ticks) == 1
    assert ticks[0].max_instances == 1, "two cycles must never run concurrently"


def test_loop_tick_can_be_disabled() -> None:
    """LOOP_INTERVAL_MINUTES=0 leaves only the fixed open/close jobs."""
    from app.config import get_settings

    settings = get_settings()
    original = settings.loop_interval_minutes
    settings.loop_interval_minutes = 0
    try:
        assert not [j for j in _jobs() if j.func_ref.endswith("job_loop_tick")]
    finally:
        settings.loop_interval_minutes = original


def test_an_exits_tick_marks_the_book_every_minute() -> None:
    """An option's premium was only read once per 15-minute cycle.

    The premium stop and the +1R bank are only as good as the mark behind them:
    a contract could print +60% and decay back under the bank trigger without
    anything looking. The exit-only tick runs the manager alone, every minute.
    """
    exits = [j for j in _jobs() if j.func_ref.endswith("job_exits_tick")]

    assert len(exits) == 1
    assert exits[0].max_instances == 1, "two exits ticks must never run concurrently"
    assert "minute='*/1'" in str(exits[0].trigger)


def test_exit_tick_can_be_disabled() -> None:
    """EXIT_INTERVAL_MINUTES=0 leaves exits on the loop cadence alone."""
    from app.config import get_settings

    settings = get_settings()
    original = settings.exit_interval_minutes
    settings.exit_interval_minutes = 0
    try:
        assert not [j for j in _jobs() if j.func_ref.endswith("job_exits_tick")]
    finally:
        settings.exit_interval_minutes = original


def test_exit_tick_skips_while_a_cycle_holds_the_lock(monkeypatch) -> None:
    """Overlapping ticks must skip, not race each other for the book.

    Both read the book and then place orders against it: two managers working
    the same option plan would each bank half of three contracts — one of them
    short a contract the account no longer holds.
    """
    from app.agents.orchestrator import Orchestrator
    from app.scheduler import jobs

    ticks: list[str] = []
    monkeypatch.setattr(Orchestrator, "manage_open", lambda self: ticks.append("tick") or [])

    assert jobs._LOOP_LOCK.acquire(blocking=False)
    try:
        jobs.job_exits_tick()
        assert ticks == [], "a tick overlapping a running cycle must be skipped"
    finally:
        jobs._LOOP_LOCK.release()

    jobs.job_exits_tick()
    assert ticks == ["tick"]


@pytest.mark.parametrize("job_name", ["job_market_open", "job_intraday"])
def test_the_fixed_cycles_take_the_same_lock_as_the_ticks(monkeypatch, job_name) -> None:
    """The 09:30 and 13:00 crons used to call the orchestrator without the lock.

    `max_instances` only covers one job, and the fixed cycles are separate jobs:
    a 14:30 UTC `job_intraday` and the `*/15` tick that fires in the same minute
    ran as two overlapping cycles on a dozen days — each managing a book the
    other was already selling from.
    """
    from app.agents.orchestrator import Orchestrator
    from app.scheduler import jobs

    ran: list[str] = []
    monkeypatch.setattr(Orchestrator, "run_loop", lambda self: ran.append("cycle") or [])
    job = getattr(jobs, job_name)

    assert jobs._LOOP_LOCK.acquire(blocking=False)
    try:
        job()
        assert ran == [], "a fixed cycle overlapping a running cycle must be skipped"
    finally:
        jobs._LOOP_LOCK.release()

    job()
    assert ran == ["cycle"]
