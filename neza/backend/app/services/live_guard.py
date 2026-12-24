"""The master switch for real money.

Going live is not one flag. Three settings have to agree, and until now none of
them was enforced: `config.py` documents that LIVE "additionally requires
ENABLE_LIVE=true", but the dashboard toggle flipped `AlpacaBroker._live_enabled`
and re-pointed the base URL at `api.alpaca.markets` no matter what the
environment said. One careless POST moved real money.

So `enable_live` is the lock and this module is what turns it: the toggle asks
before it routes anything, and startup re-checks the persisted flag so a flag
left on from a previous run cannot silently re-arm live trading after a restart
with the environment changed underneath it.

The credentials are the fourth lock and the honest one: Alpaca paper keys answer
401 on the live host, so a half-configured install fails closed rather than
placing an order. `scripts/preflight_live.py` verifies that against both hosts
without placing anything.
"""
from __future__ import annotations

import httpx

from ..config import Settings

LIVE_HOST = "https://api.alpaca.markets"


def live_host_problem(settings: Settings, timeout: float = 10.0) -> str | None:
    """Ask the live host whether the configured keys are live keys.

    `ENABLE_LIVE=true` and `TRADING_MODE=LIVE` are the operator's consent; they
    say nothing about the credentials. Paper keys answer 401 on the live host,
    and a switch flipped on a 401 host would leave the bot unable to trade
    anything at all. So the switch checks the fourth lock before it commits.
    This is a read of `GET /v2/account` and cannot move money.
    """
    key, secret = settings.alpaca_keys(live=True)
    headers = {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
    }
    try:
        resp = httpx.get(f"{LIVE_HOST}/v2/account", headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        return f"live host unreachable ({exc.__class__.__name__}) — live keys unconfirmed"
    if resp.status_code == 200:
        return None
    if resp.status_code in (401, 403):
        return "live host rejected the Alpaca keys (401) — paper keys are not live keys"
    return f"live host answered {resp.status_code} — live keys unconfirmed"


def live_blockers(settings: Settings) -> list[str]:
    """Every reason live trading is not authorised, in operator terms.

    Returned as a list rather than a bool so a caller can show the whole
    checklist at once instead of revealing one missing setting per attempt.
    """
    blockers: list[str] = []
    if not settings.enable_live:
        blockers.append("ENABLE_LIVE is not true in neza/.env")
    if settings.trading_mode != "LIVE":
        blockers.append(f"TRADING_MODE is {settings.trading_mode}, must be LIVE")
    if not settings.alpaca_api_key.strip():
        blockers.append("ALPACA_API_KEY is empty")
    if not settings.alpaca_secret_key.strip():
        blockers.append("ALPACA_SECRET_KEY is empty")
    return blockers


def live_authorized(settings: Settings) -> bool:
    """True only when the operator has said, in writing, that this is live."""
    return not live_blockers(settings)
