"""One shared secret between the dashboard and the API.

The backend binds `0.0.0.0` so a phone on the same Wi-Fi can load the built
dashboard from uvicorn and hold `/ws` on one origin. That is what made the phone
usable, and it also put the order-placing routes — POST /api/broker/orders, the
live-trading toggle, the kill switch — in reach of anything else on the network.
The bind address was never the access control; this is.

Two ways in, because a browser cannot set a header on a WebSocket upgrade:

    Authorization: Bearer <token>   on every fetch (frontend/src/lib/api.ts)
    ?token=<token>                  on the /ws handshake (frontend/src/lib/ws.ts)

What stays public is only what the lock screen needs to render itself: `/` and
the built bundle, plus `/api/system/health`, which returns an app name and is
what the launchd agent and `make status` poll to decide the server is up. With
no `API_TOKEN` set the check is off and the API is as open as it was before —
that is the migration default, and the startup log says so.
"""
from __future__ import annotations

import secrets

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ..config import get_settings

# Answered without a token even though they sit under the guarded prefix.
PUBLIC_PATHS = frozenset({"/api/system/health"})


def token_required() -> str:
    """The configured token, or "" when the API is deliberately left open."""
    return get_settings().api_token.strip()


def token_ok(candidate: str | None) -> bool:
    """True if `candidate` is the configured token.

    `secrets.compare_digest` rather than `==` so the comparison does not stop at
    the first wrong byte and leak the token one character at a time to anything
    that can measure a response. An empty configuration accepts everything.
    """
    expected = token_required()
    if not expected:
        return True
    if not candidate:
        return False
    return secrets.compare_digest(candidate, expected)


def bearer_token(header: str | None) -> str | None:
    """Pull the token out of `Authorization: Bearer <token>`.

    Only the Bearer scheme counts. A bare token in the header, or one in a query
    string on a plain fetch, is not accepted: those forms end up in access logs
    and browser history, and the WS query parameter exists only because the
    WebSocket API gives the client nowhere else to put it.
    """
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def needs_token(path: str) -> bool:
    """True if this path is behind the guard."""
    return path.startswith("/api/") and path not in PUBLIC_PATHS


class ApiTokenMiddleware:
    """401 every guarded request that does not carry the token.

    Plain ASGI rather than `@app.middleware("http")`: the Starlette decorator is
    `BaseHTTPMiddleware`, which wraps the response in a task and re-chunks it,
    and `/api/nodes/execute/stream` is a server-sent-event stream whose whole
    value is arriving one frame at a time. This passes the scope through
    untouched.

    Added to the app *before* CORSMiddleware so CORS stays outermost: a browser
    preflight is an unauthenticated OPTIONS and has to be answered before this
    could refuse it, and a 401 has to carry CORS headers to be readable.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not needs_token(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        if token_ok(bearer_token(Headers(scope=scope).get("authorization"))):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"detail": "Not authenticated"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)
