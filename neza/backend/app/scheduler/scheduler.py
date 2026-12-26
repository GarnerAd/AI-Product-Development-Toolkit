"""Scheduler wiring: run the loop continuously, plus the open/close and
self-improvement jobs. Times are US Eastern; jobs are plain functions so they
can be invoked directly in tests and manual runs.

The recurring tick is the autonomous part. Fixed times alone meant the system
took three looks a day: a trade could reach its target at 10:15 and give the
whole move back by 16:05 without anything re-reading the position. Every
`loop_interval_minutes` the loop now manages what is open and then looks for a
new entry — 24/7, because crypto does not observe the equity session.

Two cadences, because the costs are nothing alike. The exits tick every
`exit_interval_minutes` and runs the position manager alone: it is what reads an
option's premium, and the premium stop and +1R bank are only as good as how
often they are looked at. The full cycle keeps its slower cadence, since it
re-runs every strategy backtest and the news model.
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

# The loop tick fires half a minute after the exit tick, not on it. Both are
# cron expressions on the same minutes (1 divides 15), so at :00/:15/:30/:45 the
# two fired in the same instant and the exit tick — the cheaper job, so the one
# that reaches the lock first — took it, dropping the loop's whole slot. The
# exit tick reads the book and finishes in a few seconds; half a minute is
# clear of it without moving the cadence.
LOOP_TICK_SECOND = 30


class Scheduler:
    def __init__(self, timezone: str = "America/New_York") -> None:
        self._scheduler = BackgroundScheduler(timezone=timezone)

    def start(self) -> None:
        weekdays = "mon-fri"
        plan = (
            ("market_open", jobs.job_market_open, dict(day_of_week=weekdays, hour=9, minute=30)),
            ("intraday", jobs.job_intraday, dict(day_of_week=weekdays, hour=13, minute=0)),
            ("workflow", jobs.job_workflow, dict(day_of_week=weekdays, hour=13, minute=30)),
            ("market_close", jobs.job_market_close, dict(day_of_week=weekdays, hour=16, minute=5)),
            (
                "nightly_review",
                jobs.job_nightly_review,
                dict(day_of_week=weekdays, hour=23, minute=30),
            ),
            (
                "weekly_proposals",
                jobs.job_weekly_proposals,
                dict(day_of_week="mon", hour=2, minute=0),
            ),
        )
        for job_id, func, trigger_args in plan:
            self._scheduler.add_job(
                func,
                CronTrigger(timezone=MARKET_TZ, **trigger_args),
                # A readable id: `/api/system/scheduler` lists jobs by it, and
                # "loop_tick next runs at …" is the line an operator looks for
                # when the loop has gone quiet.
                id=job_id,
                max_instances=1,
                coalesce=True,
            )

        self._add_loop_tick()
        self._add_exits_tick()
        self._scheduler.start()

    @staticmethod
    def _trigger(
        minutes: int, *, market_hours_only: bool, second: int = 0
    ) -> CronTrigger | IntervalTrigger:
        """The trigger for a cadence, pinned to New York like every other job.

        `second` offsets the fire time inside the minute. Both ticks are cron
        expressions on the same minutes — 1 is a divisor of 15 — so with the
        default they fired in the same instant, the exit tick took the loop lock
        first and the loop's whole 15-minute slot was dropped (seen live at
        00:45:00 UTC: exit tick ran for 2.9 s, loop tick skipped).
        """
        if market_hours_only:
            # Cron keeps the tick inside the session; APScheduler runs this in
            # the scheduler's timezone, so the hours are New York hours.
            return CronTrigger(
                timezone=MARKET_TZ,
                day_of_week="mon-fri",
                hour="9-16",
                minute=f"*/{minutes}",
                second=second,
            )
        if 60 % minutes == 0:
            return CronTrigger(timezone=MARKET_TZ, minute=f"*/{minutes}", second=second)
        return IntervalTrigger(minutes=minutes, timezone=MARKET_TZ)

    def _add_loop_tick(self) -> None:
        """Register the recurring autonomous cycle, if one is configured."""
        from ..config import get_settings

        settings = get_settings()
        minutes = int(settings.loop_interval_minutes or 0)
        if minutes <= 0:
            return

        self._scheduler.add_job(
            jobs.job_loop_tick,
            self._trigger(
                minutes,
                market_hours_only=settings.loop_market_hours_only,
                # Half a minute clear of the exit tick, which fires on the
                # minute and finishes in a few seconds.
                second=LOOP_TICK_SECOND,
            ),
            id="loop_tick",
            max_instances=1,
            # A tick delayed by a slow cycle should run once, not pile up.
            coalesce=True,
            misfire_grace_time=max(60, minutes * 60),
        )

    def _add_exits_tick(self) -> None:
        """Register the exit-only tick, which marks the book at its own cadence.

        Separate from the loop because the two have nothing in common in cost:
        this one is a book read and a price lookup, the loop is the whole
        analyst/strategy/decision pipeline. One per minute is affordable for
        exits and unthinkable for entries.
        """
        from ..config import get_settings

        settings = get_settings()
        minutes = int(settings.exit_interval_minutes or 0)
        if minutes <= 0:
            return

        self._scheduler.add_job(
            jobs.job_exits_tick,
            self._trigger(minutes, market_hours_only=settings.loop_market_hours_only),
            id="exits_tick",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=max(60, minutes * 60),
        )

    def jobs(self) -> list[dict]:
        """Every registered job, for `/api/system/scheduler`.

        A dead loop is invisible from the outside: no trades, no rows, no error.
        The next fire time is the one thing that says whether the scheduler is
        still willing to run the tick at all, and it costs nothing to expose.
        """
        return [
            {
                "id": job.id,
                # APScheduler writes `module:function`; the bare function name is
                # what the log lines and the tests refer to.
                "job": job.func_ref.replace(":", ".").rsplit(".", 1)[-1],
                "trigger": str(job.trigger),
                "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
                "max_instances": job.max_instances,
                "pending": bool(job.pending),
            }
            for job in self._scheduler.get_jobs()
        ]

    def shutdown(self) -> None:
        self._scheduler.shutdown(wait=False)
