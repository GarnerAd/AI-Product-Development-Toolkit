"""Turn the application's own logging on — one place, once per process.

Every `logger.info(...)` in the backend used to be invisible: nothing configured
a handler, so records below WARNING were dropped and the only lines that ever
reached the log were uvicorn's and APScheduler's stderr output. That is how the
15-minute loop tick could stop firing for nine hours with no line anywhere to
say whether it was skipped, failed, or never called: the skip message, the
`except` traceback, and the swallowed audit write were all below the threshold
nobody had set.

`configure_logging` is called once from the app's lifespan. It attaches a single
stderr handler to the `app` logger tree — every module in this package logs
under `app.*` — and leaves root, uvicorn and APScheduler alone, so their own
handlers keep working and nothing is printed twice. `propagate` stays on, so a
test's `caplog` and any handler a host adds to root still see the records.

The one thing it does touch outside `app.*` is a filter: the dashboard sends the
API token in the `/ws` query string (a WebSocket upgrade cannot carry a header),
and uvicorn logs the URL it accepted — token and all — to the error log, which
is the file people paste into a bug report.
"""
from __future__ import annotations

import logging
import logging.config
import re

# Timestamp first so a log can be read against trade timestamps, then the level
# padded to a fixed width so the logger name lines up down the file.
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# `?token=abc123&x=1` → `?token=***&x=1`, in a bare URL or inside quotes.
_TOKEN_PARAM = re.compile(r"((?:^|[?&\s\"'])token=)[^&\s\"']*")

# uvicorn's loggers plus this package's tree. Filters on a *handler* catch
# propagated records too; filters on a logger only catch what is logged to it,
# so both ends are covered, and the record is rewritten in place.
_REDACTED_LOGGERS = ("", "app", "uvicorn", "uvicorn.access", "uvicorn.error")


class RedactTokenFilter(logging.Filter):
    """Blank out `token=` in a record before it is formatted anywhere.

    The record is re-rendered and stored as a finished message, because the URL
    arrives as an argument to uvicorn's `'%s - "WebSocket %s" [accepted]'`
    template — rewriting `record.msg` alone would leave the token in `args`.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 — a broken record must still be logged
            return True
        if "token=" in message:
            record.msg = _TOKEN_PARAM.sub(r"\1***", message)
            record.args = None
        return True


def _install_token_redaction() -> None:
    """Put `RedactTokenFilter` on the loggers and handlers that print anything."""
    for name in _REDACTED_LOGGERS:
        logger = logging.getLogger(name)
        for target in (logger, *logger.handlers):
            if not any(isinstance(f, RedactTokenFilter) for f in target.filters):
                target.addFilter(RedactTokenFilter())


def configure_logging(level: str = "INFO") -> None:
    """Attach a stderr handler to the `app` logger tree at `level`.

    Idempotent enough to call on every start: `dictConfig` replaces the handler
    it added last time rather than stacking another one.
    """
    logging.config.dictConfig(
        {
            "version": 1,
            # uvicorn configures its own loggers before the lifespan runs; they
            # must not be switched off by this.
            "disable_existing_loggers": False,
            "formatters": {"neza": {"format": LOG_FORMAT}},
            "handlers": {
                "stderr": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stderr",
                    "formatter": "neza",
                }
            },
            "loggers": {
                "app": {
                    "handlers": ["stderr"],
                    "level": (level or "INFO").upper(),
                    "propagate": True,
                }
            },
        }
    )
    # After dictConfig: the `app` handler it just built is one of the targets,
    # and uvicorn's own handlers were already in place before the lifespan ran.
    _install_token_redaction()
