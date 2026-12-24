"""Unit tests for the Alpaca trade-updates stream (no network calls)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.services import broker_stream as module
from app.services.broker_stream import (
    LIVE_STREAM_URL,
    PAPER_STREAM_URL,
    BrokerStream,
    StreamAuthError,
)


def _settings(**overrides: str) -> Settings:
    base = {
        "alpaca_api_key": "base-key",
        "alpaca_secret_key": "base-secret",
        "alpaca_paper_api_key": "paper-key",
        "alpaca_paper_secret_key": "paper-secret",
        "alpaca_live_api_key": "live-key",
        "alpaca_live_secret_key": "live-secret",
    }
    base.update(overrides)
    return Settings(**base)


def _stream(
    monkeypatch: pytest.MonkeyPatch, *, live: bool, settings: Settings | None = None
) -> BrokerStream:
    settings = settings or _settings()
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.brokers.base.get_broker",
        lambda: SimpleNamespace(live_enabled=live),
    )
    return BrokerStream()


class _FakeWS:
    def __init__(self, reply: dict) -> None:
        self._reply = reply
        self.sent: list[dict] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def recv(self) -> str:
        return json.dumps(self._reply)


def test_venue_follows_the_runtime_live_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live routing means the live host *and* the live keys — the paper host
    answered "invalid live/paper account" to a live key every second."""
    live = _stream(monkeypatch, live=True)
    live_venue = live._venue()
    live_label = live.venue
    paper = _stream(monkeypatch, live=False)
    paper_venue = paper._venue()
    paper_label = paper.venue

    assert live_venue == (True, LIVE_STREAM_URL, "live-key", "live-secret")
    assert paper_venue == (False, PAPER_STREAM_URL, "paper-key", "paper-secret")
    assert live_label == "live"
    assert paper_label == "paper"


def test_venue_falls_back_to_the_default_pair_when_no_override_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(
        alpaca_paper_api_key="",
        alpaca_paper_secret_key="",
        alpaca_live_api_key="",
        alpaca_live_secret_key="",
    )
    stream = _stream(monkeypatch, live=True, settings=settings)

    assert stream._venue() == (True, LIVE_STREAM_URL, "base-key", "base-secret")


def test_backoff_doubles_per_failure_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stream(monkeypatch, live=False)
    monkeypatch.setattr(module.random, "uniform", lambda a, b: 1.0)
    real_sleep = asyncio.sleep
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(module.asyncio, "sleep", fake_sleep)

    async def run() -> None:
        for _ in range(9):
            await stream._backoff()
        await real_sleep(0)

    asyncio.run(run())

    assert slept[:4] == [1.0, 2.0, 4.0, 8.0]
    assert slept[-1] == stream._max_reconnect_delay
    assert max(slept) == stream._max_reconnect_delay


def test_rejected_key_raises_a_venue_tagged_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stream(monkeypatch, live=True)
    stream._ws = _FakeWS(
        {
            "stream": "authorization",
            "data": {"status": "unauthorized", "message": "invalid live/paper account"},
        }
    )

    with pytest.raises(StreamAuthError, match="live venue rejected the Alpaca keys"):
        asyncio.run(stream._authenticate("live-key", "live-secret", True))

    assert stream._ws.sent == [{"action": "auth", "key": "live-key", "secret": "live-secret"}]


def test_authorized_session_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _stream(monkeypatch, live=False)
    stream._ws = _FakeWS({"stream": "authorization", "data": {"status": "authorized"}})

    asyncio.run(stream._authenticate("paper-key", "paper-secret", False))


def test_missing_credentials_fail_before_dialling(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(
        alpaca_api_key="",
        alpaca_secret_key="",
        alpaca_paper_api_key="",
        alpaca_paper_secret_key="",
        alpaca_live_api_key="",
        alpaca_live_secret_key="",
    )
    stream = _stream(monkeypatch, live=False, settings=settings)

    with pytest.raises(StreamAuthError, match="no Alpaca credentials"):
        asyncio.run(stream._connect_and_run())


def test_reconnect_resets_the_backoff_so_a_venue_flip_redials_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = _stream(monkeypatch, live=False)
    stream._reconnect_delay = 32.0

    asyncio.run(stream.reconnect())

    assert stream._reconnect_delay == 1.0
    assert stream.is_connected is False


def test_auth_failure_does_not_reset_the_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """The regression: the reset lived at the top of every attempt, so a
    rejected key retried every second forever and Alpaca started answering 429s."""
    stream = _stream(monkeypatch, live=False)
    monkeypatch.setattr(module.random, "uniform", lambda a, b: 1.0)
    real_sleep = asyncio.sleep
    attempts: list[float] = []

    async def failing_connect() -> None:
        attempts.append(stream._reconnect_delay)
        raise StreamAuthError("paper venue rejected the Alpaca keys: unauthorized")

    async def fake_sleep(delay: float) -> None:
        await real_sleep(0)

    monkeypatch.setattr(stream, "_connect_and_run", failing_connect)
    monkeypatch.setattr(module.asyncio, "sleep", fake_sleep)

    async def run() -> None:
        task = asyncio.ensure_future(stream._run())
        for _ in range(200):
            await real_sleep(0)
            if len(attempts) >= 4:
                break
        stream._stop.set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    # Each attempt waited longer than the last: 1s, 2s, 4s, 8s.
    assert attempts[:4] == [1.0, 2.0, 4.0, 8.0]
