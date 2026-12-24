"""Persistent Alpaca WebSocket stream with auto-reconnect.

Subscribes to trade_updates (order fills, account and order changes) via
Alpaca's trading stream. The stream is served from the same host as the REST
API that authorises it — wss://paper-api.alpaca.markets/stream for a paper
key, wss://api.alpaca.markets/stream for a live one — and Alpaca issues keys
per venue, so both the URL and the key pair follow the broker's runtime
live/paper switch. Polls the account endpoint for account-status changes
(balance, equity, buying power). Emits received events through a simple
in-process pub/sub bus so other components (risk layer, frontend WS, logging)
can subscribe without tight coupling.

Live prices are handled separately by ``market_data.alpaca_stream``. This
connector intentionally covers only trade_updates and account polling.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Callable

import websockets

from ..config import get_settings

logger = logging.getLogger(__name__)

PAPER_STREAM_URL = "wss://paper-api.alpaca.markets/stream"
LIVE_STREAM_URL = "wss://api.alpaca.markets/stream"
ACCOUNT_POLL_INTERVAL = 30  # seconds — Alpaca doesn't push balance changes via WS


class StreamAuthError(RuntimeError):
    """Credentials are unusable for the venue the broker is on (rejected or missing)."""


class BrokerStream:
    """Maintains a persistent WebSocket connection to Alpaca's stream."""

    def __init__(self) -> None:
        settings = get_settings()
        self._settings = settings
        self._key = settings.alpaca_api_key.strip()
        self._secret = settings.alpaca_secret_key.strip()
        self._paper = settings.alpaca_paper

        self._ws: websockets.WebSocketClientProtocol | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._connected = asyncio.Event()
        self._callbacks: list[Callable[[dict], None]] = []
        self._reconnect_delay = 1.0
        self._max_reconnect_delay = 60.0
        self._account: dict | None = None
        self._last_account_poll = 0.0
        self.last_error: str | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set() and self._ws is not None

    @property
    def account(self) -> dict | None:
        return self._account

    @property
    def venue(self) -> str:
        """'live' or 'paper' — the host this stream is pointed at right now."""
        return "live" if self._live_venue() else "paper"

    def _live_venue(self) -> bool:
        """Whether the broker is routing to the live API right now.

        The broker's runtime switch is the authority: it is what the REST
        client (and therefore every order and fill the stream reports) uses.
        ``ALPACA_PAPER`` is only the startup fallback when no broker exists.
        """
        try:
            from ..brokers.base import get_broker

            flag = getattr(get_broker(), "live_enabled", None)
            if isinstance(flag, bool):
                return flag
        except Exception:
            pass
        return not self._paper

    def _venue(self) -> tuple[bool, str, str, str]:
        """(live, url, key, secret) for the venue the broker is on right now."""
        live = self._live_venue()
        resolver = getattr(self._settings, "alpaca_keys", None)
        if resolver is not None:
            key, secret = resolver(live)
        else:
            key, secret = self._key, self._secret
        return live, (LIVE_STREAM_URL if live else PAPER_STREAM_URL), key.strip(), secret.strip()

    def add_callback(self, cb: Callable[[dict], None]) -> None:
        self._callbacks.append(cb)

    def _emit(self, event: dict) -> None:
        for cb in self._callbacks:
            try:
                cb(event)
            except Exception:
                logger.exception("Stream callback failed")

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._disconnect()

    async def reconnect(self) -> None:
        """Drop the current socket so the next attempt re-reads venue + keys.

        The live/paper switch changes the host *and* the key pair under the
        stream, so the existing socket cannot simply be kept: it would keep
        reporting the other account. Closing it ends the receive loop and the
        supervisor reconnects immediately (delay reset) against the new venue.
        """
        self._reconnect_delay = 1.0
        await self._disconnect()

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                try:
                    await self._connect_and_run()
                finally:
                    # A socket that closed cleanly (server side, or a venue
                    # switch via reconnect()) still has to be retried, but not
                    # in a hot loop.
                    await self._disconnect()
                if not self._stop.is_set():
                    await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except StreamAuthError as exc:
                # Credentials are wrong for the venue the broker is on. This
                # will not fix itself on the next second, so it backs off with
                # everything else and logs one line instead of a traceback.
                self.last_error = str(exc)
                logger.error("Alpaca trade stream auth rejected: %s", exc)
                if not self._stop.is_set():
                    await self._backoff()
            except Exception as exc:
                self.last_error = f"{exc.__class__.__name__}: {exc}"
                logger.exception("Stream error, reconnecting...")
                if not self._stop.is_set():
                    await self._backoff()

    async def _backoff(self) -> None:
        """Sleep before the next attempt, doubling the wait on each failure.

        The delay is reset only after a successful authentication (see
        ``_connect_and_run``): resetting it at the top of the attempt meant a
        rejected key retried every second for the life of the process, which
        Alpaca answers with 429s.
        """
        delay = min(self._reconnect_delay, self._max_reconnect_delay)
        logger.info("Reconnecting to Alpaca trade stream in %.1fs", delay)
        await asyncio.sleep(delay * random.uniform(0.8, 1.25))
        self._reconnect_delay = min(self._reconnect_delay * 2, self._max_reconnect_delay)

    async def _connect_and_run(self) -> None:
        live, url, key, secret = self._venue()
        if not key or not secret:
            raise StreamAuthError(
                f"no Alpaca credentials for the {self.venue} venue — set "
                "ALPACA_API_KEY/SECRET_KEY (or the per-venue pair) in neza/.env"
            )
        logger.info("Connecting to Alpaca trade stream (%s)", "live" if live else "paper")
        async with websockets.connect(url) as ws:
            self._ws = ws
            await self._authenticate(key, secret, live)
            await self._subscribe()
            # Only a session that got past auth resets the backoff.
            self._reconnect_delay = 1.0
            self.last_error = None
            self._connected.set()
            logger.info("Alpaca trade stream connected (%s)", "live" if live else "paper")

            async def recv_loop():
                async for message in ws:
                    await self._handle_message(message)

            async def poll_loop():
                while not self._stop.is_set() and self.is_connected:
                    now = time.time()
                    if now - self._last_account_poll >= ACCOUNT_POLL_INTERVAL:
                        await self._poll_account()
                        self._last_account_poll = now
                    await asyncio.sleep(5)

            await asyncio.gather(recv_loop(), poll_loop())

    async def _authenticate(self, key: str, secret: str, live: bool) -> None:
        assert self._ws is not None
        auth_msg = {"action": "auth", "key": key, "secret": secret}
        await self._ws.send(json.dumps(auth_msg))
        response = await self._ws.recv()
        data = json.loads(response)
        auth_data = data.get("data", {})
        if auth_data.get("status") == "authorized":
            logger.info("Alpaca trade stream authenticated (%s)", "live" if live else "paper")
        else:
            message = auth_data.get("message") or data.get("message") or data
            raise StreamAuthError(
                f"{self.venue} venue rejected the Alpaca keys: {message}"
            )

    async def _subscribe(self) -> None:
        assert self._ws is not None
        listen_msg = {
            "action": "listen",
            "data": {"streams": ["trade_updates"]},
        }
        await self._ws.send(json.dumps(listen_msg))

    async def _handle_message(self, message: str) -> None:
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            return

        # Alpaca trading stream wraps events as {"stream": "...", "data": {...}}
        stream_name = data.get("stream") or data.get("msg") or data.get("type") or "unknown"
        event_data = data.get("data", data)

        # ACKs — don't emit these as data events
        if stream_name in ("authenticated", "authorization", "listening"):
            return

        self._emit(
            {
                "type": stream_name,
                "data": event_data,
                "ts": time.time(),
            }
        )

    async def _poll_account(self) -> None:
        from ..brokers.base import get_broker

        broker = get_broker()
        if broker.name != "alpaca":
            return
        try:
            account = await asyncio.to_thread(broker.get_account)
            self._account = {
                "cash": account.cash,
                "equity": account.equity,
                "buying_power": account.buying_power,
            }
            self._emit(
                {
                    "type": "account_update",
                    "data": self._account,
                    "ts": time.time(),
                }
            )
        except Exception:
            logger.exception("Failed to poll account")

    async def _disconnect(self) -> None:
        self._connected.clear()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
