"""The API is on the Wi-Fi now, so it asks for a token.

`make app` and `make supervise` bind 0.0.0.0 so a phone can load the built
dashboard from uvicorn — and that same bind puts POST /api/broker/orders, the
live-trading toggle and the kill switch in reach of anything else on the
network. The bind address was never the access control; this is.

These tests pin the shape of the guard: what it protects, what it has to leave
open for the lock screen to exist at all, that a refused request is refused
before it reaches a route, and that an unset token leaves the API exactly as
open as it was before.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main
from app.config import get_settings

TOKEN = "a-token-only-the-operator-has"


@pytest.fixture()
def locked(monkeypatch: pytest.MonkeyPatch) -> str:
    """A server that has a token configured."""
    monkeypatch.setenv("API_TOKEN", TOKEN)
    get_settings.cache_clear()
    yield TOKEN
    get_settings.cache_clear()


def _client() -> TestClient:
    # No context manager: the lifespan would start the scheduler and the broker.
    return TestClient(main.create_app())


def test_api_without_a_token_is_401(locked: str) -> None:
    response = _client().get("/api/system/meta")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    # Nothing about the system comes back with the refusal.
    assert "app_name" not in response.text


def test_a_bearer_token_opens_the_api(locked: str) -> None:
    client = _client()
    response = client.get("/api/system/meta", headers={"Authorization": f"Bearer {locked}"})
    assert response.status_code == 200
    assert response.json()["app_name"] == "Neza"


def test_the_wrong_token_is_refused(locked: str) -> None:
    client = _client()
    for header in (
        "Bearer not-the-token",
        "Bearer ",
        f"Basic {locked}",  # the secret in the wrong scheme
        locked,  # a bare token, no scheme
    ):
        assert client.get("/api/system/meta", headers={"Authorization": header}).status_code == 401


def test_a_query_string_token_is_not_accepted_on_a_fetch(locked: str) -> None:
    """`?token=` belongs to the WebSocket handshake and nowhere else.

    The browser WebSocket API has no way to set a header, so that one connection
    type gets the query parameter; putting it on fetches would sprinkle the
    token into browser history and every access log line.
    """
    assert _client().get(f"/api/system/meta?token={locked}").status_code == 401


def test_unknown_api_paths_are_401_not_404(locked: str) -> None:
    """The guard answers before the router, so it cannot be used to enumerate."""
    assert _client().get("/api/nope").status_code == 401


def test_the_shell_loads_without_a_token(locked: str) -> None:
    """`/` has to answer: the lock screen is work that happens in the browser.

    Not asserting 200 — an unbuilt checkout serves a 404 there — only that the
    guard is not standing in front of the page that asks for the token.
    """
    assert _client().get("/").status_code != 401


def test_health_is_public_for_the_supervisor_probe(locked: str) -> None:
    """`make status` and the launchd agent poll this to decide the API is up.

    It returns an app name and nothing else, and a probe that needs the secret
    would mean the secret on disk wherever the supervisor is installed.
    """
    response = _client().get("/api/system/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "app": "Neza"}


def test_a_cors_preflight_is_answered_without_a_token(locked: str) -> None:
    """Preflight carries no credentials, so it cannot be behind the guard."""
    response = _client().options(
        "/api/system/meta",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert response.status_code < 400
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_a_refusal_is_readable_from_another_origin(locked: str) -> None:
    """CORS has to stay outermost, or the phone sees an opaque network error
    instead of the 401 the lock screen keys off."""
    response = _client().get("/api/system/meta", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 401
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_the_ws_handshake_needs_the_token(locked: str) -> None:
    client = _client()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=not-the-token"):
            pass


def test_the_token_opens_the_stream(locked: str) -> None:
    client = _client()
    with client.websocket_connect(f"/ws?token={locked}") as ws:
        hello = ws.receive_json()
    assert hello["type"] == "hello"


def test_without_a_token_configured_the_api_stays_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """The migration default: unset is the pre-token behaviour, no lock screen.

    The startup log warns about it, so it is a decision someone made, not a
    setting that silently did nothing.
    """
    monkeypatch.setenv("API_TOKEN", "")
    get_settings.cache_clear()
    try:
        assert _client().get("/api/system/meta").status_code == 200
    finally:
        get_settings.cache_clear()
