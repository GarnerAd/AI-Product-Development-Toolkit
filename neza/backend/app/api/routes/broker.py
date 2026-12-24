"""Broker book endpoints: account, positions, order history, and manual orders.

Reads are unauthenticated like the rest of the terminal. The one write path —
`POST /orders` — runs through `trade_gate`, which separates hard blockers from
overridable warnings (see that module for the policy).
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from ...brokers.base import BrokerUnavailable, get_broker
from ...schemas.agent import Order, Side
from ...schemas.broker import (
    AccountView,
    FillView,
    OrderOutcome,
    OrderRequest,
    OrderView,
    PositionView,
)
from ...services import broker_book, protection, trade_gate
from ...services.control import is_kill_switch_active
from ...services.market_data.alpaca_stream import get_live_quote_cache
from ...services.market_data.calendar import market_sessions
from ...services.market_data.crypto_stream import get_crypto_quote_cache

logger = logging.getLogger(__name__)

router = APIRouter()


def _last_price(symbol: str) -> float | None:
    """Newest print for a symbol, from whichever feed carries it."""
    for cache in (get_live_quote_cache(), get_crypto_quote_cache()):
        quote = cache.get(symbol)
        if quote is not None:
            return quote.price
    return None


def _us_equities_open() -> bool:
    return any(s.market == "NY" and s.is_open for s in market_sessions())


@router.get("/account", response_model=AccountView)
def account() -> AccountView:
    try:
        return broker_book.account_view()
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/positions", response_model=list[PositionView])
def positions() -> list[PositionView]:
    try:
        return broker_book.position_views()
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/orders", response_model=list[OrderView])
def orders(
    status: str = Query("all", pattern="^(all|open|closed)$"),
    limit: int = Query(50, ge=1, le=500),
) -> list[OrderView]:
    try:
        return broker_book.order_views(status=status, limit=limit)
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/orders/{order_id}")
def cancel_order(order_id: str) -> dict:
    """Cancel one resting order.

    404 means the broker no longer has anything to cancel — usually because it
    already filled or expired, which is not an error worth alarming about.
    """
    try:
        cancelled = get_broker().cancel_order(order_id)
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        broker_book.invalidate()

    if not cancelled:
        raise HTTPException(
            status_code=404, detail=f"order {order_id} is unknown or already final"
        )
    logger.info("cancelled order %s", order_id)
    return {"cancelled": True, "order_id": order_id}


@router.post("/orders", response_model=OrderOutcome)
def place_order(body: OrderRequest) -> OrderOutcome:
    """Submit a manual order through the hybrid gate.

    Returns `needs_confirmation` with warnings when the caller must re-send with
    `override: true`. Returns `blocked` when a blocker exists, or when any
    warning exists in LIVE mode — neither can be overridden.
    """
    symbol = body.symbol.strip().upper()
    try:
        book = broker_book.snapshot()
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    account_view = book["account"]
    held = next((p for p in book["positions"] if p.symbol == symbol), None)
    last_price = _last_price(symbol)

    report = trade_gate.evaluate(
        symbol=symbol,
        side=body.side,
        quantity=body.quantity,
        order_type=body.order_type,
        limit_price=body.limit_price,
        stop_loss=body.stop_loss,
        last_price=last_price,
        equity=account_view.equity,
        buying_power=account_view.buying_power,
        held_quantity=held.quantity if held else 0.0,
        held_market_value=held.market_value if held else 0.0,
        crypto_status=account_view.crypto_status,
        market_open=_us_equities_open(),
        kill_switch=is_kill_switch_active(),
        mode=account_view.mode,
    )

    live = account_view.mode == "live"

    if report.blockers:
        return OrderOutcome(
            status="blocked",
            blockers=report.blockers,
            warnings=report.warnings,
            mode=account_view.mode,
            order_value=report.order_value,
        )

    # In LIVE a warning is as good as a blocker; in PAPER the operator may
    # proceed, but only after seeing what they are waving through.
    if report.warnings and (live or not body.override):
        return OrderOutcome(
            status="blocked" if live else "needs_confirmation",
            warnings=report.warnings,
            mode=account_view.mode,
            order_value=report.order_value,
        )

    is_crypto = "/" in symbol
    order = Order(
        symbol=symbol,
        side=Side(body.side),
        quantity=body.quantity,
        order_type=body.order_type,
        limit_price=body.limit_price,
        # Crypto venues only accept gtc/ioc.
        time_in_force="gtc" if is_crypto and body.time_in_force == "day" else body.time_in_force,
        stop_loss=body.stop_loss,
        reference_price=last_price,
    )

    try:
        fill = get_broker().place_order(order)
    except BrokerUnavailable as exc:
        logger.warning("manual order failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        # Either way the book may have moved (or the cache may be stale).
        broker_book.invalidate()

    # A manual sell that empties the position must not leave its stop behind.
    if body.side == "sell" and fill.quantity > 0:
        try:
            protection.tidy_after_close(get_broker(), symbol)
        except BrokerUnavailable:
            logger.warning("could not tidy protective stops for %s", symbol)

    logger.info(
        "manual order %s %s %g -> %s (%s)",
        body.side,
        symbol,
        body.quantity,
        fill.status.value,
        fill.reason or "no reason",
    )

    return OrderOutcome(
        status="submitted",
        warnings=report.warnings,
        overridden=bool(report.warnings) and body.override,
        mode=account_view.mode,
        order_value=report.order_value,
        fill=FillView(
            order_id=fill.order_id,
            symbol=fill.symbol,
            side=fill.side.value,
            quantity=fill.quantity,
            fill_price=fill.fill_price,
            status=fill.status.value,
            reason=fill.reason,
        ),
    )

