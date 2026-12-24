"""Alpaca crypto prices, polled over REST.

Crypto trades 24/7, so it is what keeps this tape moving when US equities are
closed for the night or the weekend.

The obvious implementation — a second WebSocket alongside the equity stream —
is not available: Alpaca's Basic plan allows one concurrent market-data
connection (`406 connection limit exceeded`), and the equity stream holds it.
Its crypto WebSocket also delivered no trades for this account even when it was
the only connection, while the REST endpoints returned current prints. Rather
than trade live equities for live crypto, crypto is polled.

The snapshots endpoint is the right shape for a chip: latest trade plus prior
daily close for every pair in one request, so one call per interval covers the
whole tape instead of one call per symbol.
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from ...config import get_settings
from .alpaca_stream import LiveQuoteCache, epoch_from_iso

logger = logging.getLogger(__name__)

CRYPTO_SNAPSHOTS_URL = "https://data.alpaca.markets/v1beta3/crypto/us/snapshots"

# Ten seconds is frequent enough to see crypto move on screen and costs six
# requests a minute — negligible against the 200/min data allowance.
POLL_INTERVAL = 10.0

_crypto_cache = LiveQuoteCache()


def get_crypto_quote_cache() -> LiveQuoteCache:
    """Return the process-wide cache of Alpaca crypto prices."""
    return _crypto_cache


class AlpacaCryptoFeed:
    """Polls Alpaca crypto snapshots into the shared quote cache."""

    def __init__(self, cache: LiveQuoteCache | None = None, interval: float = POLL_INTERVAL) -> None:
        settings = get_settings()
        self._key = settings.alpaca_api_key.strip()
        self._secret = settings.alpaca_secret_key.strip()
        self._symbols = settings.alpaca_crypto_symbol_list
        self._cache = cache or _crypto_cache
        self._interval = interval
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._polls = 0
        self._failures = 0

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self._symbols)

    @property
    def stats(self) -> dict:
        """Expose health without leaking credentials: counts only."""
        return {"polls": self._polls, "failures": self._failures, "interval": self._interval}

    async def start(self) -> None:
        if self._task is not None:
            return
        if not self._key or not self._secret or not self._symbols:
            logger.info("Alpaca crypto feed disabled: credentials or symbols are not configured")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="alpaca-crypto-feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        # No reconnect bookkeeping needed: a failed poll simply retries next tick.
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.poll)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — never kill the poller
                self._failures += 1
                logger.warning("Alpaca crypto snapshot poll failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                pass

    def poll(self) -> None:
        """Fetch one round of snapshots. Separated out so tests drive it directly."""
        response = httpx.get(
            CRYPTO_SNAPSHOTS_URL,
            headers={
                "APCA-API-KEY-ID": self._key,
                "APCA-API-SECRET-KEY": self._secret,
            },
            params={"symbols": ",".join(self._symbols)},
            timeout=10.0,
        )
        response.raise_for_status()
        self._polls += 1
        self._ingest(response.json())

    def _ingest(self, payload: dict) -> None:
        """Map a snapshots payload onto the cache (price + previous close)."""
        if not isinstance(payload, dict):
            return
        # Alpaca wraps the rows in "snapshots"; older shapes return them flat.
        snapshots = payload.get("snapshots")
        if not isinstance(snapshots, dict):
            snapshots = payload

        for symbol, snapshot in snapshots.items():
            if not isinstance(snapshot, dict):
                continue
            latest_trade = snapshot.get("latestTrade") or {}
            daily_bar = snapshot.get("dailyBar") or {}
            previous_bar = snapshot.get("prevDailyBar") or {}
            price = latest_trade.get("p", daily_bar.get("c"))
            if not isinstance(price, (int, float)):
                continue
            previous_close = previous_bar.get("c")
            self._cache.update(
                symbol,
                float(price),
                float(previous_close) if isinstance(previous_close, (int, float)) else None,
                # The trade's own timestamp, not the moment we polled, so a
                # stalled upstream feed shows up as stale instead of live.
                updated_at=epoch_from_iso(latest_trade.get("t")),
            )
