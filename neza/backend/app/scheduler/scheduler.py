"""Scheduler wiring: run the loop continuously, plus the open/close and
self-improvement jobs. Times are US Eastern; jobs are plain functions so they
can be invoked directly in tests and manual runs.

The recurring tick is the autonomous part. Fixed times alone meant the system
took three looks a day: a trade could reach its target at 10:15 and give the
whole move back by 16:05 without anything re-reading the position. Every
`loop_interval_minutes` the loop now manages what is open and then looks for a
new entry — 24/7, because crypto does not observe the equity session.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import jobs

# Passed to every trigger explicitly. A CronTrigger with no timezone falls back
# to the machine's local zone, which is not necessarily New York — on a GMT host
# that silently moved "09:30" to 04:30 ET, before the market opens.
MARKET_TZ = ZoneInfo("America/New_York")


class Scheduler:
    def __init__(self, timezone: str = "America/New_York") -> None:
        self._scheduler = BackgroundScheduler(timezone=timezone)

    def start(self) -> None:
        weekdays = "mon-fri"
        plan = (
            (jobs.job_market_open, dict(day_of_week=weekdays, hour=9, minute=30)),
            (jobs.job_intraday, dict(day_of_week=weekdays, hour=13, minute=0)),
            (jobs.job_workflow, dict(day_of_week=weekdays, hour=13, minute=30)),
            (jobs.job_market_close, dict(day_of_week=weekdays, hour=16, minute=5)),
            (jobs.job_nightly_review, dict(day_of_week=weekdays, hour=23, minute=30)),
            (jobs.job_weekly_proposals, dict(day_of_week="mon", hour=2, minute=0)),
        )
        for func, trigger_args in plan:
            self._scheduler.add_job(
                func,
                CronTrigger(timezone=MARKET_TZ, **trigger_args),
                max_instances=1,
                coalesce=True,
            )

        self._add_loop_tick()
        self._scheduler.start()

    def _add_loop_tick(self) -> None:
        """Register the recurring autonomous cycle, if one is configured."""
        from ..config import get_settings

        settings = get_settings()
        minutes = int(settings.loop_interval_minutes or 0)
        if minutes <= 0:
            return

        if settings.loop_market_hours_only:
            # Cron keeps the tick inside the session; APScheduler runs this in
            # the scheduler's timezone, so the hours are New York hours.
            trigger = CronTrigger(
                timezone=MARKET_TZ, day_of_week="mon-fri", hour="9-16", minute=f"*/{minutes}"
            )
        elif 60 % minutes == 0:
            trigger = CronTrigger(timezone=MARKET_TZ, minute=f"*/{minutes}")
        else:
            trigger = IntervalTrigger(minutes=minutes, timezone=MARKET_TZ)

        self._scheduler.add_job(
            jobs.job_loop_tick,
            trigger,
            max_instances=1,
            # A tick delayed by a slow cycle should run once, not pile up.
            coalesce=True,
            misfire_grace_time=max(60, minutes * 60),
        )

    def shutdown(self) -> None:
        self._scheduler.shutdown(wait=False)
