"""The scheduler has to be readable from outside: what it will run, what it did.

A loop that stops firing fails in the quietest possible way — no failing job, no
error, no row. The next fire time and the per-tick run/skip/failure counters are
then the only things that can tell a working bot from a silent one.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.scheduler import ticks
from app.scheduler.scheduler import Scheduler


@pytest.fixture(autouse=True)
def _clean_counters():
    ticks.reset()
    yield
    ticks.reset()


def _summary() -> list[dict]:
    scheduler = Scheduler()
    scheduler.start()
    try:
        return scheduler.jobs()
    finally:
        scheduler.shutdown()


def test_every_job_is_listed_with_an_id_and_a_next_fire_time() -> None:
    jobs = {job["id"]: job for job in _summary()}

    assert {"loop_tick", "exits_tick", "market_open", "intraday"} <= set(jobs)
    assert jobs["loop_tick"]["job"] == "job_loop_tick"
    assert "minute" in jobs["loop_tick"]["trigger"]
    # A job whose next run time is None will never fire again; that is exactly
    # the state the scheduler was in for nine hours with nothing to show it.
    assert all(job["next_run_time"] for job in jobs.values())


def test_the_loop_tick_does_not_fire_in_the_exit_tick_s_second() -> None:
    """Both ticks are cron expressions on the same minutes — 1 divides 15.

    Fired together, the exit tick takes the loop lock first (it is the cheaper
    job, it reads the book and is done in a few seconds) and the loop tick is
    skipped, losing its whole 15-minute slot. That is what the live counters
    showed at 00:45:00 UTC: exit tick ran 2.9 s, loop tick skipped. The loop tick
    is therefore offset inside the minute.
    """
    from datetime import datetime

    from app.scheduler.scheduler import LOOP_TICK_SECOND

    jobs = {job["id"]: job for job in _summary()}
    loop = datetime.fromisoformat(jobs["loop_tick"]["next_run_time"])
    exits = datetime.fromisoformat(jobs["exits_tick"]["next_run_time"])

    assert loop.second == LOOP_TICK_SECOND and LOOP_TICK_SECOND != 0
    assert exits.second == 0
    # Still the same cadence: the loop tick lands on a quarter hour.
    assert loop.minute % 15 == 0


def test_a_completed_tick_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agents.orchestrator import Orchestrator
    from app.scheduler import jobs as job_module

    ran: list[str] = []
    monkeypatch.setattr(Orchestrator, "run_loop", lambda self: ran.append("cycle") or [])

    job_module.job_loop_tick()

    entry = ticks.snapshot()["job_loop_tick"]
    assert ran == ["cycle"]
    assert entry["runs"] == 1
    assert entry["skips"] == 0
    assert entry["failures"] == 0
    assert entry["last_run_at"] is not None
    assert entry["last_duration_s"] is not None


def test_a_skipped_tick_is_counted_rather_than_only_logged() -> None:
    """A skipped tick leaves no row, so the counter is the only evidence it fired."""
    from app.scheduler import jobs as job_module

    assert job_module._LOOP_LOCK.acquire(blocking=False)
    try:
        job_module.job_loop_tick()
    finally:
        job_module._LOOP_LOCK.release()

    entry = ticks.snapshot()["job_loop_tick"]
    assert entry["skips"] == 1
    assert entry["runs"] == 0
    assert entry["last_skip_at"] is not None
    assert entry["last_skip_reason"]


def test_a_failed_tick_is_counted_and_still_does_not_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agents.orchestrator import Orchestrator
    from app.scheduler import jobs as job_module

    def _boom(self):
        raise RuntimeError("broker down mid-cycle")

    monkeypatch.setattr(Orchestrator, "run_loop", _boom)

    job_module.job_loop_tick()  # the scheduler must survive a bad tick

    entry = ticks.snapshot()["job_loop_tick"]
    assert entry["failures"] == 1
    assert entry["runs"] == 0
    assert "broker down mid-cycle" in entry["last_error"]


def test_the_route_serves_the_jobs_and_the_counters() -> None:
    from app.api.routes.system import scheduler_status

    ticks.record_skip("job_loop_tick", "another cycle holds the loop lock")
    scheduler = Scheduler()
    scheduler.start()
    try:
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(scheduler=scheduler))
        )
        payload = scheduler_status(request)
    finally:
        scheduler.shutdown()

    assert isinstance(payload["enabled"], bool)
    assert {"loop_tick", "exits_tick"} <= {job["id"] for job in payload["jobs"]}
    assert payload["ticks"]["job_loop_tick"]["skips"] == 1


def test_the_route_still_answers_when_the_scheduler_is_off() -> None:
    from app.api.routes.system import scheduler_status

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(scheduler=None)))
    payload = scheduler_status(request)

    assert payload["jobs"] == []
    assert payload["ticks"] == {}
