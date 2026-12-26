"""One IP-wide cool-down gate for every outbound yfinance call.

Yahoo's limiter counts requests per client IP — not per endpoint and not per
module — so a 429 seen by the fundamentals path has to silence the market-data
batch too, and the other way round. Two independent cool-downs is how the IP
stays hot for half a day: one half of the app waits while the other half keeps
knocking.

One flat window is not enough: it re-arms the penalty. The log for 2026-12-26
has a refusal at 18:40, 18:50, 19:00 and so on to 21:28 — thirty of them, ten
minutes apart, and not one answer in three hours. The block outlives the
window, so knocking at its end is what keeps it going. Each consecutive refusal
therefore doubles the wait, up to `MAX_COOLDOWN_SECONDS`, until Yahoo answers
again (`record_success`) and the escalation starts over.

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

# The cap on that doubling: a block that survives five refusals is measured in
# hours, and knocking through it every ten minutes is what keeps the IP inside
# the penalty window. Four hours is quiet enough to be forgiven by, and still
# short enough that a forgiven IP is noticed the same session.
MAX_COOLDOWN_SECONDS = 4 * 3600.0

_lock = threading.Lock()
_cooldown_until = 0.0
_last_error: BaseException | None = None
# Consecutive refusals since the last request Yahoo answered; 0 means the base
# window applies again.
_streak = 0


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
    """Start (or extend) the cool-down after Yahoo refused a request.

    The window doubles with every consecutive *window* that ends in a refusal —
    ten minutes, twenty, forty, eighty, capped at `MAX_COOLDOWN_SECONDS` — so a
    block that outlasts one window is met with quiet instead of another knock
    that would renew it.

    A refusal that lands inside an open window is the same episode, not a new
    one: the quotes path, the curve and the overview all ask within a second of
    each other and all three take the same 429. Counting those three separately
    would leap the window three doublings deep on one burst.
    """
    global _cooldown_until, _last_error, _streak
    with _lock:
        _last_error = exc
        if _cooldown_until > time.monotonic():
            return
        _streak += 1
        window = min(COOLDOWN_SECONDS * 2 ** (_streak - 1), MAX_COOLDOWN_SECONDS)
        _cooldown_until = time.monotonic() + window


def record_success() -> None:
    """Yahoo answered: end the escalation.

    Guarded on the gate being open, because a partial batch can carry both a
    refusal and real rows — the refusal is the news in that case, not the rows.
    """
    global _streak
    with _lock:
        if _cooldown_until > time.monotonic():
            return
        _streak = 0


def needs_probe() -> bool:
    """True while recovering: refused before, and the gate is open again.

    The next call back should go out as one request rather than a batch. Waking
    a limiter with a burst is how the penalty gets renewed rather than lifted.
    """
    with _lock:
        return _streak > 0 and _cooldown_until <= time.monotonic()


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
    global _cooldown_until, _last_error, _streak
    with _lock:
        _cooldown_until = 0.0
        _last_error = None
        _streak = 0
