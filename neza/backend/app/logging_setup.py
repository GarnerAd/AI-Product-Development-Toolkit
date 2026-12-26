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
"""
from __future__ import annotations

import logging.config

# Timestamp first so a log can be read against trade timestamps, then the level
# padded to a fixed width so the logger name lines up down the file.
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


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
