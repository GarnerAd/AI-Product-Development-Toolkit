"""Nothing configured logging, so every record below WARNING was dropped.

The loop's own diagnostics — a skipped tick, a failed placement, a dropped audit
write — are all `logger.info`, and with no handler on the `app` tree none of them
was ever printed. That is how nine hours of a dead loop tick left no line in the
log to read.
"""
from __future__ import annotations

import logging

import pytest

from app.logging_setup import RedactTokenFilter, configure_logging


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


def test_the_ws_token_is_redacted_out_of_the_log(app_logger) -> None:
    """uvicorn logs the URL it accepted, and the token travels in that URL.

    A WebSocket upgrade cannot carry a header, so `/ws?token=...` is the only
    form the dashboard can use — which put the secret in
    `.logs/backend.supervisor.err.log`, the file people paste into a bug report.
    """
    configure_logging("INFO")
    uvicorn_logger = logging.getLogger("uvicorn.error")
    seen: list[str] = []

    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())  # type: ignore[method-assign]
    uvicorn_logger.addHandler(handler)
    # uvicorn sets its own logger to INFO; outside uvicorn the level is
    # inherited from root (WARNING) and the record would be dropped here.
    level, uvicorn_logger.level = uvicorn_logger.level, logging.INFO
    try:
        # uvicorn's own template, arguments and all: the URL is an argument, so
        # rewriting record.msg alone would leave the token in record.args.
        uvicorn_logger.info(
            '%s - "WebSocket %s" [accepted]', ("192.168.1.189", 51225), "/ws?token=s3cret-token"
        )
    finally:
        uvicorn_logger.removeHandler(handler)
        uvicorn_logger.setLevel(level)

    assert seen
    assert "s3cret-token" not in seen[-1]
    assert "token=***" in seen[-1]
    # Still a line worth reading: the host and the path survive.
    assert "192.168.1.189" in seen[-1] and "WebSocket /ws" in seen[-1]


def test_a_record_without_a_token_is_untouched(app_logger, capsys) -> None:
    configure_logging("INFO")

    logging.getLogger("app.scheduler.jobs").info("GET /api/system/meta -> 401")

    assert "GET /api/system/meta -> 401" in capsys.readouterr().err


def test_redaction_is_installed_once_across_restarts(app_logger) -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    installed = [f for f in logging.getLogger("uvicorn.error").filters if isinstance(f, RedactTokenFilter)]
    assert len(installed) == 1
