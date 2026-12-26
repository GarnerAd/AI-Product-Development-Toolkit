"""Background jobs: the trading-loop cadence and self-improvement."""
from __future__ import annotations

import logging
import threading
import time

from . import ticks

logger = logging.getLogger("neza.jobs")

# The loop places orders, so two overlapping cycles would race each other's
# reads of the book — one sizing against positions the other has already sold.
# APScheduler's max_instances only covers a single job, and the open/close jobs
# are separate, so the exclusion lives here.
_LOOP_LOCK = threading.Lock()


def _run_guarded(name: str, label: str, run) -> None:
    """Run one order-placing cycle under the loop lock and record the outcome.

    Every job that can place an order goes through here — the two recurring
    ticks *and* the fixed open/midday cycles, which used to call the orchestrator
    directly. Without the lock a 09:30 `job_market_open` and the `*/15` tick that
    fires in the same minute ran concurrently: the database shows two overlapping
    cycles at 14:30 and 18:00 UTC on a dozen days, each reading a book the other
    was already trading against.

    The outcome is counted in `ticks` as well as logged: a skip leaves no row in
    `agent_messages`, so the counter is the only way the dashboard can tell a
    live scheduler from one whose ticks are all being skipped.
    """
    if not _LOOP_LOCK.acquire(blocking=False):
        # A cycle is still running (a slow broker, a long fill wait). Skipping
        # is correct: the next tick is only minutes away.
        logger.info("%s skipped — a cycle is still running", label)
        ticks.record_skip(name, "another cycle holds the loop lock")
        return
    started = time.monotonic()
    try:
        run()
    except Exception as exc:  # noqa: BLE001 — a failed tick must not stop the scheduler
        logger.exception("scheduled %s failed", label)
        ticks.record_failure(name, f"{type(exc).__name__}: {exc}")
    else:
        ticks.record_run(name, time.monotonic() - started)
    finally:
        _LOOP_LOCK.release()


def job_market_open() -> None:
    from ..agents.orchestrator import Orchestrator

    _run_guarded("job_market_open", "market-open cycle", lambda: Orchestrator().run_loop())


def job_intraday() -> None:
    from ..agents.orchestrator import Orchestrator

    _run_guarded("job_intraday", "intraday cycle", lambda: Orchestrator().run_loop())


def job_loop_tick() -> None:
    """One autonomous cycle: manage what is open, then look for a new entry."""
    from ..agents.orchestrator import Orchestrator

    _run_guarded("job_loop_tick", "loop tick", lambda: Orchestrator().run_loop())


def job_exits_tick() -> None:
    """The fast tick: review the open book and trade exits, nothing else.

    An option's premium, and the premium stop and +1R bank that read it, are the
    one thing in the loop that goes stale within minutes — a full cycle every
    15 minutes was the only look they got. This tick runs the manager alone on
    the quotes that are already streaming, so the premium is marked at this
    cadence and a winner is banked on the tick it turns profitable.

    It takes the *same* lock as the loop cycle: both read the book and then
    place orders against it, and a bank sized twice from one plan would sell the
    contracts twice. A skipped tick costs a minute; a raced one costs the book.
    """
    from ..agents.orchestrator import Orchestrator

    _run_guarded("job_exits_tick", "exit tick", lambda: Orchestrator().manage_open())


def job_market_close() -> None:
    from ..agents.monitor import MonitorAgent
    from ..agents.orchestrator import live_portfolio_or_default

    MonitorAgent().monitor(live_portfolio_or_default())


def job_nightly_review() -> None:
    from ..services.self_improvement import nightly_review

    nightly_review()


def job_weekly_proposals() -> None:
    from ..services.self_improvement import weekly_proposals

    weekly_proposals()


def job_workflow() -> None:
    """Run the NODE-screen workflow that is currently deployed."""
    from ..services.nodes.executor import execute_active_workflow

    try:
        execute_active_workflow()
    except Exception:  # noqa: BLE001 — a bad graph must not kill the scheduler
        logger.exception("scheduled workflow failed")