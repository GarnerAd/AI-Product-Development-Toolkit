"""The scheduler must fire on New York time, not the host's clock."""
from __future__ import annotations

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
