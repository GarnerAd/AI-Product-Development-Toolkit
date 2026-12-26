"""A tiny thread-safe TTL cache.

Market data is fetched in batches and cached for a short window so the UI and
the WebSocket ticker do not hammer upstream providers on every request.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Generic, TypeVar

T = TypeVar("T")


class TTLCache(Generic[T]):
    def __init__(self, default_ttl: float = 900.0) -> None:
        self._default_ttl = default_ttl
        # key -> (expires_at, value). The expiry lives on the entry rather than
        # on the cache so one cache can hold answers of different lifetimes: a
        # live series is good for hours, a throttled one for a couple of minutes.
        self._data: dict[str, tuple[float, T]] = {}
        self._lock = threading.Lock()

    def get_or_set(self, key: str, factory: Callable[[], T], ttl: float | None = None) -> T:
        lifetime = ttl if ttl is not None else self._default_ttl
        with self._lock:
            hit = self._data.get(key)
            if hit is not None and time.monotonic() < hit[0]:
                return hit[1]
        # Compute outside the lock so a slow fetch never blocks other reads.
        value = factory()
        self.set(key, value, ttl=lifetime)
        return value

    def get(self, key: str) -> T | None:
        """The cached value if still fresh, else None — without a factory."""
        with self._lock:
            hit = self._data.get(key)
            if hit is not None and time.monotonic() < hit[0]:
                return hit[1]
        return None

    def set(self, key: str, value: T, ttl: float | None = None) -> None:
        """Store a value computed elsewhere — a batched answer can also answer
        each item's own key, so the per-item lookups do not re-fetch."""
        lifetime = ttl if ttl is not None else self._default_ttl
        with self._lock:
            self._data[key] = (time.monotonic() + lifetime, value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()