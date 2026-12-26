"""One IP-wide cool-down gate for every outbound yfinance call.

Yahoo's limiter counts requests per client IP — not per endpoint and not per
module — so a 429 seen by the fundamentals path has to silence the market-data
batch too, and the other way round. Two independent cool-downs is how the IP
stays hot for half a day: one half of the app waits while the other half keeps
knocking.

State is process-wide (the backend serves every caller from one process). A
restart clears it, which is fine: the point is to stop a retry storm inside a
running server, not to remember an outage across deploys.
"""
from __future__ import annotations

import threading
import time

# Yahoo's 429s clear on their own after minutes, not seconds. Ten minutes is the
# value the fundamentals path already settled on; sharing it means a throttled
# window costs one refused request per caller instead of a retry every 15 min.
COOLDOWN_SECONDS = 600.0

_lock = threading.Lock()
_cooldown_until = 0.0
_last_error: BaseException | None = None


def is_rate_limit(exc: BaseException | str) -> bool:
    """Yahoo throttling surfaces as YFRateLimitError or inside the message.

    Accepts a raw string too: `yf.download` never raises, it reports failures as
    the `repr()` of the exception in `yfinance.shared._ERRORS`.
    """
    name = type(exc).__name__.lower()
    text = f"{exc}".lower()
    return (
        "ratelimit" in name
        or "too many requests" in text
        or "rate limit" in text
        or "429" in text
    )


def mark_rate_limited(exc: BaseException) -> None:
    """Start (or extend) the cool-down after Yahoo refused a request."""
    global _cooldown_until, _last_error
    with _lock:
        _cooldown_until = time.monotonic() + COOLDOWN_SECONDS
        _last_error = exc


def remaining() -> float:
    """Seconds left in the cool-down; 0.0 means yfinance may be called."""
    with _lock:
        return max(0.0, _cooldown_until - time.monotonic())


def in_cooldown() -> bool:
    return remaining() > 0.0


def last_error() -> BaseException | None:
    with _lock:
        return _last_error


def reset() -> None:
    """Clear the gate: for tests, and for an operator who just fixed the network."""
    global _cooldown_until, _last_error
    with _lock:
        _cooldown_until = 0.0
        _last_error = None
