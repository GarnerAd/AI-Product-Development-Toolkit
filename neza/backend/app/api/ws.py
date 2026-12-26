"""WebSocket streaming endpoint.

Provides `/ws`, pushing the latest stock ticker chips every second and
answering `ping` with `pong` so the frontend can measure end-to-end latency.
Alpaca trade events update the cache immediately; this endpoint fans the cache
out to browsers without exposing Alpaca credentials to the client.

The broker book (account + positions) rides along on the same stream but is
refreshed far less often — those figures come from REST, and hammering Alpaca
every second would burn the rate limit for no visible gain.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..config import get_settings
from ..services import broker_book
from ..services.market_data.provider import get_provider
from .auth import token_ok

logger = logging.getLogger(__name__)

BOOK_REFRESH_SECONDS = 5.0

_book: dict | None = None
_book_at = 0.0

router = APIRouter()


def _book_payload() -> dict | None:
    """Account + positions, refreshed at most every few seconds.

    Never raises: a broker outage must not interrupt the price stream, so the
    last good book (or nothing at all) is sent instead.
    """
    global _book, _book_at
    now = time.time()
    if _book is not None and now - _book_at < BOOK_REFRESH_SECONDS:
        return _book
    try:
        book = broker_book.snapshot()
        _book = {
            "account": book["account"].model_dump(),
            "positions": [p.model_dump() for p in book["positions"]],
        }
        _book_at = now
    except Exception:  # noqa: BLE001 — the price stream outranks the book
        logger.debug("broker book unavailable for stream", exc_info=True)
        return _book
    return _book



class ConnectionManager:
    """Tracks connected WebSocket clients and fans out messages."""

    def __init__(self) -> None:
        self._active: list[WebSocket] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._active.append(ws)

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self._active:
            self._active.remove(ws)

    async def broadcast(self, message: dict) -> None:
        stale: list[WebSocket] = []
        for ws in self._active:
            try:
                await ws.send_json(message)
            except Exception:  # noqa: BLE001
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)


manager = ConnectionManager()


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    # The one place a query-string token is accepted: the browser WebSocket API
    # gives the client no way to set a header on the upgrade. Refused before
    # `accept`, so a rejection is a failed handshake — no frames, no hello, and
    # nothing about the book.
    if not token_ok(ws.query_params.get("token")):
        await ws.close(code=1008)
        return
    await manager.connect(ws)
    await ws.send_json({"type": "hello", "app": get_settings().app_name, "t": time.time()})
    try:
        while True:
            # Drain inbound messages (ping) without blocking the ticker.
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=1.0)
                msg = json.loads(raw)
                if msg.get("type") == "ping":
                    await ws.send_json({"type": "pong", "t": msg.get("t")})
            except asyncio.TimeoutError:
                pass

            chips = await asyncio.to_thread(get_provider().ticker_chips)
            data: dict = {"chips": [c.model_dump() for c in chips]}
            book = await asyncio.to_thread(_book_payload)
            if book is not None:
                data.update(book)
            await ws.send_json({"type": "tick", "data": data, "t": time.time()})
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(ws)