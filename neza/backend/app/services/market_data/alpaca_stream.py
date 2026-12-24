"""Alpaca IEX stock-data stream and process-local quote cache.

The execution stream at ``paper-api.alpaca.markets`` only reports account and
order events.  This module is intentionally separate: it connects to Alpaca's
market-data WebSocket and maintains the current prices used by the dashboard.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass

import httpx
import websockets

from ...config import get_settings

logger = logging.getLogger(__name__)

DATA_URL = "wss://stream.data.alpaca.markets/v2/{feed}"
SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots"


@dataclass(frozen=True)
class LiveQuote:
    """Latest trade and previous regular-session close for one symbol."""

    price: float
    previous_close: float | None
    updated_at: float

    @property
    def change_pct(self) -> float:
        if not self.previous_close:
            return 0.0
        return round((self.price / self.previous_close - 1.0) * 100.0, 3)


def epoch_from_iso(value) -> float | None:
    """Parse an Alpaca trade timestamp ("2026-12-12T10:31:23.77Z") to epoch seconds.

    Using the trade's *own* timestamp matters: the cache also records when it was
    written, and a poll or reconnect would otherwise make an old print look
    current.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class LiveQuoteCache:
    """Thread-safe in-memory store shared by REST and browser WebSocket paths."""

    def __init__(self) -> None:
        self._quotes: dict[str, LiveQuote] = {}
        self._lock = threading.Lock()

    def update(
        self,
        symbol: str,
        price: float,
        previous_close: float | None = None,
        updated_at: float | None = None,
    ) -> None:
        normalized = symbol.upper()
        with self._lock:
            prior = self._quotes.get(normalized)
            self._quotes[normalized] = LiveQuote(
                price=float(price),
                previous_close=previous_close if previous_close is not None else (prior.previous_close if prior else None),
                updated_at=updated_at if updated_at is not None else time.time(),
            )

    def get(self, symbol: str) -> LiveQuote | None:
        with self._lock:
            return self._quotes.get(symbol.upper())

    def snapshot(self) -> dict[str, LiveQuote]:
        with self._lock:
            return dict(self._quotes)


_quote_cache = LiveQuoteCache()


def get_live_quote_cache() -> LiveQuoteCache:
    """Return the process-wide cache of Alpaca market-data prices."""
    return _quote_cache


class AlpacaMarketDataStream:
    """Reconnectable Alpaca IEX trade stream for the dashboard watchlist."""

    def __init__(self, cache: LiveQuoteCache | None = None) -> None:
        settings = get_settings()
        self._key = settings.alpaca_api_key.strip()
        self._secret = settings.alpaca_secret_key.strip()
        self._feed = settings.alpaca_market_data_feed
        self._symbols = settings.alpaca_market_data_symbol_list
        self._cache = cache or get_live_quote_cache()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._connected = asyncio.Event()
        self._reconnect_delay = 1.0

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self._symbols)

    @property
    def feed(self) -> str:
        return self._feed

    @property
    def cached_symbols(self) -> tuple[str, ...]:
        return tuple(sorted(self._cache.snapshot()))

    async def start(self) -> None:
        if self._task is not None or not self._key or not self._secret or not self._symbols:
            if not self._key or not self._secret:
                logger.info("Alpaca market-data stream disabled: credentials are not configured")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="alpaca-market-data")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._connected.clear()

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                try:
                    await asyncio.to_thread(self._seed_snapshots)
                except Exception as exc:  # noqa: BLE001
                    # A snapshot is useful for day-change percentages, but a
                    # transient REST failure must not prevent live trades.
                    logger.warning("Alpaca market-data snapshot unavailable: %s", exc)
                await self._connect_and_consume()
                self._reconnect_delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._connected.clear()
                logger.warning("Alpaca market-data stream disconnected: %s", exc)
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(self._reconnect_delay * 2, 60.0)

    async def _connect_and_consume(self) -> None:
        url = DATA_URL.format(feed=self._feed)
        async with websockets.connect(url, open_timeout=10, ping_interval=20, ping_timeout=20) as ws:
            await ws.send(json.dumps({"action": "auth", "key": self._key, "secret": self._secret}))
            await self._wait_for(ws, "authenticated")
            await ws.send(json.dumps({"action": "subscribe", "trades": self._symbols}))
            await self._wait_for(ws, "subscription")
            self._connected.set()
            logger.info("Alpaca %s market-data stream connected for %s", self._feed, ", ".join(self._symbols))

            async for raw in ws:
                self._handle_payload(raw)

    async def _wait_for(self, ws, expected_type: str) -> None:
        """Process messages until the expected protocol acknowledgement arrives."""
        while True:
            payload = await ws.recv()
            messages = self._decode(payload)
            for message in messages:
                if message.get("T") == "error":
                    raise RuntimeError(message.get("msg", "Alpaca market-data stream error"))
                if message.get("T") == "success" and message.get("msg") == expected_type:
                    return
                if message.get("T") == expected_type:
                    return
                self._handle_message(message)

    @staticmethod
    def _decode(raw: str | bytes) -> list[dict]:
        decoded = json.loads(raw)
        if isinstance(decoded, dict):
            return [decoded]
        return [item for item in decoded if isinstance(item, dict)] if isinstance(decoded, list) else []

    def _handle_payload(self, raw: str | bytes) -> None:
        for message in self._decode(raw):
            self._handle_message(message)

    def _handle_message(self, message: dict) -> None:
        if message.get("T") != "t":
            return
        symbol, price = message.get("S"), message.get("p")
        if not isinstance(symbol, str) or not isinstance(price, (int, float)):
            return
        # Carry the trade's own timestamp so the UI can tell a live print from
        # yesterday's close.
        self._cache.update(symbol, float(price), updated_at=epoch_from_iso(message.get("t")))

    def _seed_snapshots(self) -> None:
        """Prime current prices and day-change references before streaming begins."""
        headers = {
            "APCA-API-KEY-ID": self._key,
            "APCA-API-SECRET-KEY": self._secret,
        }
        response = httpx.get(
            SNAPSHOTS_URL,
            headers=headers,
            params={"symbols": ",".join(self._symbols), "feed": self._feed},
            timeout=10.0,
        )
        response.raise_for_status()
        snapshots = response.json()
        for symbol, snapshot in snapshots.items():
            if not isinstance(snapshot, dict):
                continue
            latest_trade = snapshot.get("latestTrade") or {}
            daily_bar = snapshot.get("dailyBar") or {}
            previous_bar = snapshot.get("prevDailyBar") or {}
            price = latest_trade.get("p", daily_bar.get("c"))
            previous_close = previous_bar.get("c")
            if isinstance(price, (int, float)):
                self._cache.update(
                    symbol,
                    float(price),
                    float(previous_close) if isinstance(previous_close, (int, float)) else None,
                    updated_at=epoch_from_iso(latest_trade.get("t")),
                )