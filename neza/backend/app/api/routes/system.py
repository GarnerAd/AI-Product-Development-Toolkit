"""System endpoints: health, meta, broker and scheduler status, live-trading
switch, and live session indicators."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request

from ...config import get_settings
from ...db import get_session
from ...db.models import SystemFlag
from ...services.llm.deepseek import llm_status
from ...services.live_guard import live_blockers, live_authorized, live_host_problem
from ...services.market_data.provider import get_provider

logger = logging.getLogger(__name__)

router = APIRouter()

# How long the account snapshot behind `/broker/health` may age before the
# endpoint re-reads it from the broker.
_ACCOUNT_TTL = 15.0


def _fresh_account(state, broker) -> tuple[dict | None, float | None]:
    """Keep the account snapshot behind `/broker/health` honest.

    `broker_checked_at` used to be written once, in the lifespan, and never
    again: the endpoint reported "checked 9 hours ago" next to an account the
    dashboard had refreshed a second earlier. Re-read the account once the
    snapshot has aged out; a broker that cannot answer leaves the last known
    values and their timestamp in place rather than inventing a fresh one.
    """
    account = getattr(state, "broker_account", None)
    checked_at = getattr(state, "broker_checked_at", None)
    if broker is None or not getattr(broker, "is_available", lambda: False)():
        return account, checked_at
    now = time.time()
    if checked_at is not None and now - checked_at < _ACCOUNT_TTL:
        return account, checked_at
    try:
        fresh = broker.get_account()
    except Exception:  # noqa: BLE001 — a health line must never fail the screen
        logger.warning("broker account refresh failed; serving the last check", exc_info=True)
        return account, checked_at
    snapshot = {
        "cash": fresh.cash,
        "equity": fresh.equity,
        "buying_power": fresh.buying_power,
    }
    state.broker_account = snapshot
    state.broker_checked_at = now
    return snapshot, now


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "app": get_settings().app_name}


@router.get("/scheduler")
def scheduler_status(request: Request) -> dict:
    """What the scheduler is registered to run, and what its ticks have done.

    The 15-minute loop stopped completing cycles for nine hours and there was
    nothing to look at: no failing job, no missed-run warning, no row. This
    route is the missing reading — the next fire time for every job, and the
    run/skip/failure counts for the ticks that can place orders.
    """
    from ...scheduler import ticks as tick_stats

    settings = get_settings()
    scheduler = getattr(request.app.state, "scheduler", None)
    return {
        "enabled": bool(settings.enable_scheduler),
        "loop_interval_minutes": settings.loop_interval_minutes,
        "exit_interval_minutes": settings.exit_interval_minutes,
        "loop_market_hours_only": settings.loop_market_hours_only,
        "jobs": scheduler.jobs() if scheduler is not None else [],
        "ticks": tick_stats.snapshot(),
    }


@router.get("/broker/health")
def broker_health(request: Request) -> dict:
    """Broker and stream connection status."""
    state = request.app.state
    broker = getattr(state, "broker", None)
    stream = getattr(state, "stream", None)
    market_data_stream = getattr(state, "market_data_stream", None)
    account, checked_at = _fresh_account(state, broker)
    return {
        "broker": broker.name if broker else None,
        "available": broker.is_available() if broker else False,
        "connected": getattr(state, "broker_connected", False),
        "stream_connected": stream.is_connected if stream else False,
        # Which venue the trade stream is talking to, and why it is down when
        # it is: 'paper'/'live' plus the last auth or socket error.
        "stream_venue": getattr(stream, "venue", None),
        "stream_error": getattr(stream, "last_error", None),
        "live_trading_enabled": getattr(state, "live_trading_enabled", False),
        # Same value /meta reports: the switch, not the permission.
        "mode": "LIVE" if getattr(state, "live_trading_enabled", False) else "PAPER",
        "account": account,
        "last_checked_at": checked_at,
        "market_data": {
            "connected": market_data_stream.is_connected if market_data_stream else False,
            "feed": market_data_stream.feed if market_data_stream else None,
            "symbols": list(market_data_stream.symbols) if market_data_stream else [],
            "cached_symbols": list(market_data_stream.cached_symbols) if market_data_stream else [],
        },
        "llm": llm_status(),
    }


@router.get("/live-trading")
def live_trading_status(request: Request) -> dict:
    """Current live-trading switch status, and what still blocks it."""
    state = request.app.state
    settings = get_settings()
    enabled = getattr(state, "live_trading_enabled", False)
    blockers = live_blockers(settings)
    return {
        "enabled": enabled,
        "mode": "LIVE" if enabled else "PAPER",
        "broker": "alpaca",
        "authorized": live_authorized(settings),
        "blockers": blockers,
    }


@router.post("/live-trading/toggle")
async def live_trading_toggle(request: Request, body: dict[str, Any]) -> dict:
    """Flip the live-trading switch.

    Requires explicit confirmation: `{"confirm": true, "enabled": true}` to go live,
    or `{"confirm": true, "enabled": false}` to return to paper.
    """
    confirm = body.get("confirm", False)
    target_enabled = body.get("enabled", False)

    if not confirm:
        return {
            "error": "confirmation required",
            "message": 'Send {"confirm": true, "enabled": true} to enable live trading, or {"confirm": true, "enabled": false} to return to paper.',
        }

    # The environment is the lock, the request is only the key. Live routing is
    # refused unless the operator has also written ENABLE_LIVE=true in .env and
    # set TRADING_MODE=LIVE, so no dashboard click can move real money on its own.
    # Turning it *off* never needs a reason and is always allowed.
    if target_enabled:
        settings = get_settings()
        blockers = live_blockers(settings)
        if blockers:
            return {
                "error": "live trading is not authorised",
                "blockers": blockers,
                "message": (
                    "Refusing to route real orders: "
                    + "; ".join(blockers)
                    + ". Set these in neza/.env, restart, then confirm again."
                ),
            }
        # Consent is not credentials. Paper keys answer 401 on the live host, and
        # a switch flipped onto a 401 host leaves the bot unable to trade at all,
        # so the key itself is tested before the flag is written.
        problem = live_host_problem(settings)
        if problem:
            return {
                "error": "live credentials were rejected",
                "blockers": [problem],
                "message": f"Refusing to route real orders: {problem}.",
            }

    state = request.app.state
    broker = getattr(state, "broker", None)

    # Persist to SystemFlag table
    session = get_session()
    flag = session.get(SystemFlag, "live_trading_enabled")
    now = datetime.now(timezone.utc)
    if flag is None:
        session.add(
            SystemFlag(
                name="live_trading_enabled",
                value="true" if target_enabled else "false",
                set_at=now,
            )
        )
    else:
        flag.value = "true" if target_enabled else "false"
        flag.set_at = now
    session.commit()
    session.close()

    # Apply to running broker
    if broker and hasattr(broker, "live_enabled"):
        broker.live_enabled = target_enabled

    # Update app state
    state.live_trading_enabled = target_enabled

    # The trade stream is served from the venue's own host with that venue's
    # keys, so it has to re-dial: the old socket would keep reporting the
    # account we just switched away from.
    stream = getattr(state, "stream", None)
    reconnect = getattr(stream, "reconnect", None)
    if reconnect is not None:
        await reconnect()

    return {
        "enabled": target_enabled,
        "mode": "LIVE" if target_enabled else "PAPER",
        "message": (
            "LIVE TRADING ENABLED — orders will route to Alpaca's live API."
            if target_enabled
            else "Returned to PAPER trading — orders route to Alpaca's paper API."
        ),
    }


@router.get("/meta")
def meta(request: Request) -> dict:
    s = get_settings()
    return {
        "app_name": s.app_name,
        "version": s.app_version,
        "environment": s.environment,
        # The runtime switch, not TRADING_MODE: TRADING_MODE=LIVE only says the
        # install is allowed to trade live, and reporting that as the current
        # mode tells an operator watching from a phone that real money is on
        # play while every order is still routed to the paper host.
        "mode": "LIVE" if getattr(request.app.state, "live_trading_enabled", False) else "PAPER",
    }


@router.get("/sessions")
def sessions() -> dict:
    return {"sessions": [s.model_dump() for s in get_provider().sessions()]}


@router.get("/session-countdowns")
def session_countdowns_route() -> dict:
    """Status-bar market clocks: "NY 5h56 left" / "NSE in 12h41"."""
    from ...services.market_data.calendar import session_countdowns

    return {"countdowns": [c.model_dump() for c in session_countdowns()]}


@router.post("/jobs/nightly")
def run_nightly_review() -> dict:
    from ...services.self_improvement import nightly_review

    return nightly_review()


@router.post("/jobs/weekly")
def run_weekly_proposals() -> dict:
    from ...services.self_improvement import weekly_proposals

    return weekly_proposals()