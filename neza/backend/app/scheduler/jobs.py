"""Background jobs: the trading-loop cadence and self-improvement."""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger("neza.jobs")

# The loop places orders, so two overlapping cycles would race each other's
# reads of the book — one sizing against positions the other has already sold.
# APScheduler's max_instances only covers a single job, and the open/close jobs
# are separate, so the exclusion lives here.
_LOOP_LOCK = threading.Lock()


def job_market_open() -> None:
    from ..agents.orchestrator import Orchestrator

    Orchestrator().run_loop()


def job_intraday() -> None:
    from ..agents.orchestrator import Orchestrator

    Orchestrator().run_loop()


def job_loop_tick() -> None:
    """One autonomous cycle: manage what is open, then look for a new entry."""
    from ..agents.orchestrator import Orchestrator

    if not _LOOP_LOCK.acquire(blocking=False):
        # A cycle is still running (a slow broker, a long fill wait). Skipping
        # is correct: the next tick is only minutes away.
        logger.info("loop tick skipped — previous cycle still running")
        return
    try:
        Orchestrator().run_loop()
    except Exception:  # noqa: BLE001 — a failed tick must not stop the scheduler
        logger.exception("scheduled loop tick failed")
    finally:
        _LOOP_LOCK.release()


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