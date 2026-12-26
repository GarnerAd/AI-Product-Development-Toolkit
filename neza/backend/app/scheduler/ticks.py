"""What the scheduler's ticks actually did, in this process.

A job that is skipped because `max_instances` is exhausted leaves no trace:
APScheduler logs it at WARNING and the app's own skip line is an INFO record, so
with no handler configured a loop can stop firing and the only symptom is
silence. These counters are the answer to "is the loop running, and when did it
last run?" that does not depend on finding a line in a log file —
`/api/system/scheduler` serves them, and the tick functions in `jobs` write
them.

In-process on purpose. It is a health reading for the running scheduler, not an
audit trail: `agent_messages` is still the durable record of what a cycle did.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

_lock = threading.Lock()
_stats: dict[str, dict] = {}

_EMPTY = {
    "runs": 0,
    "skips": 0,
    "failures": 0,
    "last_run_at": None,
    "last_duration_s": None,
    "last_skip_at": None,
    "last_skip_reason": None,
    "last_failure_at": None,
    "last_error": None,
}


def _entry(name: str) -> dict:
    entry = _stats.get(name)
    if entry is None:
        entry = dict(_EMPTY)
        _stats[name] = entry
    return entry


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_run(name: str, seconds: float) -> None:
    """A tick completed. Recorded even when the cycle found nothing to trade."""
    with _lock:
        entry = _entry(name)
        entry["runs"] += 1
        entry["last_run_at"] = _now()
        entry["last_duration_s"] = round(seconds, 2)


def record_skip(name: str, reason: str) -> None:
    """A tick fired but did not run — another cycle held the loop lock."""
    with _lock:
        entry = _entry(name)
        entry["skips"] += 1
        entry["last_skip_at"] = _now()
        entry["last_skip_reason"] = reason


def record_failure(name: str, error: str) -> None:
    """A tick ran and raised. The traceback is in the log; the line is here."""
    with _lock:
        entry = _entry(name)
        entry["failures"] += 1
        entry["last_failure_at"] = _now()
        entry["last_error"] = error[:300]


def snapshot() -> dict[str, dict]:
    """A copy of the counters, safe to serialise into a response."""
    with _lock:
        return {name: dict(entry) for name, entry in _stats.items()}


def reset() -> None:
    """Forget everything (test helper)."""
    with _lock:
        _stats.clear()
