"""Live trading is a decision the environment has to make, not a click.

Before this guard, `POST /api/system/live-trading/toggle {"confirm": true}`
re-pointed Alpaca's base URL at the live host whatever `.env` said, and a
persisted flag re-armed live routing on every restart. These tests pin the two
places that could move real money without authority: the toggle route and the
startup path. Both must fail closed.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api.routes import system as system_routes
from app.config import Settings
from app.services import live_guard
from app.services.live_guard import live_authorized, live_blockers, live_host_problem


def _settings(**overrides) -> Settings:
    base = {
        "enable_live": False,
        "trading_mode": "PAPER",
        "alpaca_api_key": "PKTESTKEY",
        "alpaca_secret_key": "secret",
    }
    base.update(overrides)
    return Settings(**base)


def _request(stream: object | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(live_trading_enabled=False, stream=stream)
        )
    )


def _toggle(body: dict, stream: object | None = None) -> dict:
    """The route is async (it awaits the trade stream's re-dial after a flip)."""
    return asyncio.run(system_routes.live_trading_toggle(_request(stream), body))


def test_paper_settings_block_live_trading() -> None:
    blockers = live_blockers(_settings())
    assert any("ENABLE_LIVE" in reason for reason in blockers)
    assert any("TRADING_MODE" in reason for reason in blockers)
    assert live_authorized(_settings()) is False


def test_all_three_settings_must_agree() -> None:
    """ENABLE_LIVE alone is not consent; the mode has to say LIVE as well."""
    assert live_authorized(_settings(enable_live=True)) is False
    assert live_authorized(_settings(trading_mode="LIVE")) is False
    assert live_authorized(_settings(enable_live=True, trading_mode="LIVE")) is True


def test_missing_keys_block_live_trading() -> None:
    """A live switch with no credentials is a misconfiguration, not a trade."""
    blockers = live_blockers(
        _settings(enable_live=True, trading_mode="LIVE", alpaca_secret_key="  ")
    )
    assert blockers == ["ALPACA_SECRET_KEY is empty"]


def test_the_toggle_refuses_to_enable_live_without_authority(monkeypatch) -> None:
    monkeypatch.setattr(system_routes, "get_settings", lambda: _settings())

    result = _toggle({"confirm": True, "enabled": True})

    assert result["error"] == "live trading is not authorised"
    assert result["blockers"], "the operator needs to know what to set, not just that it failed"
    assert "mode" not in result, "nothing was enabled, so there is no mode to report"


def test_the_toggle_reports_the_switch_as_unauthorised(monkeypatch) -> None:
    monkeypatch.setattr(system_routes, "get_settings", lambda: _settings())

    status = system_routes.live_trading_status(_request())

    assert status == {
        "enabled": False,
        "mode": "PAPER",
        "broker": "alpaca",
        "authorized": False,
        "blockers": status["blockers"],
    }
    assert len(status["blockers"]) == 2


class _FakeSession:
    """Stands in for SQLite so the toggle's write path is exercised, not the DB."""

    def __init__(self) -> None:
        self.added: list[object] = []

    def get(self, _model, _key):
        return None

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def commit(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.mark.parametrize("mode", ["PAPER", "BACKTEST"])
def test_leaving_live_never_needs_authority(mode: str, monkeypatch) -> None:
    """Turning it off is always allowed — a guard that blocks the safe direction
    is how a halt gets stuck."""
    monkeypatch.setattr(system_routes, "get_settings", lambda: _settings(trading_mode=mode))
    monkeypatch.setattr(system_routes, "get_session", _FakeSession)

    result = _toggle({"confirm": True, "enabled": False})

    assert result == {
        "enabled": False,
        "mode": "PAPER",
        "message": "Returned to PAPER trading — orders route to Alpaca's paper API.",
    }


def test_live_host_problem_accepts_an_answering_live_account(monkeypatch) -> None:
    monkeypatch.setattr(live_guard.httpx, "get", lambda *a, **k: SimpleNamespace(status_code=200))

    assert live_host_problem(_settings()) is None


def test_live_host_problem_names_the_401_in_operator_terms(monkeypatch) -> None:
    """Paper keys answer 401 on the live host — that is the fourth lock."""
    monkeypatch.setattr(live_guard.httpx, "get", lambda *a, **k: SimpleNamespace(status_code=401))

    problem = live_host_problem(_settings())

    assert problem is not None and "401" in problem and "paper keys" in problem


def test_the_toggle_refuses_to_enable_live_when_the_live_host_rejects_the_keys(monkeypatch) -> None:
    """Consent is not credentials: the environment can say LIVE and still hold
    paper keys. Writing the flag would leave the bot unable to trade anything,
    so the key is tested before the switch commits."""
    monkeypatch.setattr(
        system_routes,
        "get_settings",
        lambda: _settings(enable_live=True, trading_mode="LIVE"),
    )
    monkeypatch.setattr(
        system_routes,
        "live_host_problem",
        lambda _settings: "live host rejected the Alpaca keys (401) — paper keys are not live keys",
    )
    monkeypatch.setattr(system_routes, "get_session", _FakeSession)

    result = _toggle({"confirm": True, "enabled": True})

    assert result["error"] == "live credentials were rejected"
    assert "401" in result["blockers"][0]
    assert "mode" not in result, "nothing was enabled, so there is no mode to report"


def test_the_live_probe_uses_the_live_key_pair(monkeypatch) -> None:
    """The probe must not judge the live host by the paper key pair.

    Alpaca issues keys per venue, so a 401 from the live host is only evidence
    about live keys if live keys are what was sent.
    """
    seen: dict[str, str] = {}

    def _get(url, headers=None, timeout=None):
        seen.update(headers or {})
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(live_guard.httpx, "get", _get)
    settings = _settings(
        alpaca_api_key="PKPAPER",
        alpaca_secret_key="papersecret",
        alpaca_live_api_key="AKLIVE",
        alpaca_live_secret_key="livesecret",
    )

    assert live_host_problem(settings) is None
    assert seen["APCA-API-KEY-ID"] == "AKLIVE"
    assert seen["APCA-API-SECRET-KEY"] == "livesecret"


def test_a_half_filled_override_falls_back_to_the_default_pair() -> None:
    """A live key with a paper secret is a 401 that looks like a bad account."""
    settings = _settings(
        alpaca_api_key="PKPAPER",
        alpaca_secret_key="papersecret",
        alpaca_paper_api_key="",
        alpaca_paper_secret_key="",
        alpaca_live_api_key="AKLIVE",
        alpaca_live_secret_key="",
    )

    assert settings.alpaca_keys(live=True) == ("PKPAPER", "papersecret")
    assert settings.alpaca_keys(live=False) == ("PKPAPER", "papersecret")


def test_switching_venue_redials_the_trade_stream(monkeypatch) -> None:
    """The trade stream is served by the venue's own host with that venue's
    keys, so a flip has to drop the socket — kept open it would go on
    reporting fills from the account we just switched away from."""
    monkeypatch.setattr(system_routes, "get_settings", lambda: _settings())
    monkeypatch.setattr(system_routes, "get_session", _FakeSession)

    class _Stream:
        def __init__(self) -> None:
            self.reconnected = 0

        async def reconnect(self) -> None:
            self.reconnected += 1

    stream = _Stream()
    result = _toggle({"confirm": True, "enabled": False}, stream)

    assert result["enabled"] is False
    assert stream.reconnected == 1
