"""Nothing configured logging, so every record below WARNING was dropped.

The loop's own diagnostics — a skipped tick, a failed placement, a dropped audit
write — are all `logger.info`, and with no handler on the `app` tree none of them
was ever printed. That is how nine hours of a dead loop tick left no line in the
log to read.
"""
from __future__ import annotations

import logging

import pytest

from app.logging_setup import configure_logging


@pytest.fixture
def app_logger():
    """Restore the `app` logger after the test — logging is process-wide."""
    logger = logging.getLogger("app")
    handlers, level = list(logger.handlers), logger.level
    yield logger
    logger.handlers = handlers
    logger.setLevel(level)


def test_the_app_logger_tree_gets_one_handler_at_the_configured_level(app_logger) -> None:
    configure_logging("INFO")

    assert app_logger.level == logging.INFO
    assert len(app_logger.handlers) == 1
    # Every module logs under `app.*`, so one configuration covers them all.
    assert logging.getLogger("app.scheduler.jobs").isEnabledFor(logging.INFO)
    assert logging.getLogger("app.agents.manager").isEnabledFor(logging.INFO)


def test_configuring_twice_does_not_stack_handlers(app_logger) -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    assert len(app_logger.handlers) == 1


def test_info_records_reach_stderr(app_logger, capsys) -> None:
    configure_logging("INFO")

    logging.getLogger("app.scheduler.jobs").info("loop tick skipped — a cycle is still running")

    assert "loop tick skipped" in capsys.readouterr().err


def test_uvicorn_loggers_are_left_alone(app_logger) -> None:
    """uvicorn configures its own; this must not switch them off or restack them."""
    uvicorn_logger = logging.getLogger("uvicorn.error")
    handlers = list(uvicorn_logger.handlers)

    configure_logging("INFO")

    assert list(uvicorn_logger.handlers) == handlers
