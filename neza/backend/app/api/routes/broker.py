"""Broker book endpoints: account, positions, order history, and manual orders.

Reads are unauthenticated like the rest of the terminal. The write paths are
the manual ticket (`POST /orders`), which runs through `trade_gate` — hard
blockers separate from overridable warnings, see that module for the policy —
and the one-click close (`POST /positions/{symbol}/close`), which is an exit
and therefore deliberately not gated.
"""
from __future__ import annotations

import logging
import time

from fastapi import APIRouter, HTTPException, Query

from ...brokers.base import BrokerUnavailable, get_broker
from ...schemas.agent import Order, OrderStatus, Side
from ...schemas.broker import (
    AccountView,
    CloseRequest,
    FillView,
    OrderOutcome,
    OrderRequest,
    OrderView,
    PositionView,
)
from ...services import broker_book, exit_plan, overrides, protection, trade_gate
from ...services.control import is_kill_switch_active
from ...services.market_data.alpaca_stream import get_live_quote_cache
from ...services.market_data.bars import bar_symbol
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


def _close_is_working(broker, symbol: str) -> bool:
    """True when a market exit covering what is held is already at the venue.

    Sent while the market is shut, a close is accepted and rests for the open:
    the position is still on the book, but the exit is decided. Asking this
    first is what keeps a second press from being refused 403 — the working
    order holds the shares — or, worse, from selling the position twice.
    """
    covered = protection.working_close_coverage(broker, symbol)
    if not covered or covered <= 0:
        return False
    bare = protection.bare_symbol(symbol)
    try:
        held = next(
            (abs(p.quantity) for p in broker.get_positions() if protection.bare_symbol(p.symbol) == bare),
            0.0,
        )
    except BrokerUnavailable:
        return False
    # The same tolerance the manager uses: a truncated quantity is not a hole.
    return covered >= held * (1.0 - 1e-4)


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


@router.post("/positions/close", response_model=OrderOutcome)
def close_position(body: CloseRequest) -> OrderOutcome:
    """Flatten one position at the market — the operator overruling the bot.

    Deliberately not run through `trade_gate`. That gate exists to protect the
    book from *taking on* risk (size, stop, buying power, session), and every
    warning it raises for an exit is either irrelevant or wrong: a
    market-closed warning fires exactly when a human most wants out, and in
    LIVE a warning is a hard block, which would make this button unusable when
    it matters most. Nothing here can open exposure — the quantity is whatever
    the broker says is held and the side is the closing one.

    The close is the exact position, not a rounded view of it, so no dust is
    left behind on a fractional or crypto holding. Once the position is gone
    the exit plan is dropped and the symbol is blocked from re-entry for
    `MANUAL_CLOSE_BLOCK_MINUTES` (`services/overrides`), so the next cycle does
    not buy straight back what the operator just sold.
    """
    symbol = body.symbol.strip()
    broker = get_broker()
    bare = protection.bare_symbol(symbol)
    try:
        book = broker_book.snapshot()
        # The raw position, not the marked-to-market view: the view rounds the
        # quantity to 6 places, and a sell for less than is held leaves a stub.
        held = next(
            (p for p in broker.get_positions() if protection.bare_symbol(p.symbol) == bare),
            None,
        )
    except BrokerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if held is None or abs(held.quantity) <= protection.DUST_QTY:
        raise HTTPException(status_code=404, detail=f"no open position in {symbol}")

    # `owned`, not `positions`: a position whose earlier close is still working
    # is off the screen's list but is exactly the one this call is asking about.
    view = next(
        (p for p in book["owned"] if protection.bare_symbol(p.symbol) == bare), None
    )
    # The venue's own convention for the order: Alpaca reports a crypto
    # position as "DOGEUSD" and takes the order as "DOGE/USD".
    trade_symbol = bar_symbol(held.symbol, held.asset_class)
    is_crypto = "/" in trade_symbol
    quantity = abs(held.quantity)
    side = "sell" if held.quantity > 0 else "buy"

    order = Order(
        symbol=trade_symbol,
        side=Side(side),
        quantity=quantity,
        order_type="market",
        # A fractional equity order has to be `day` at Alpaca; crypto has no
        # session to be open or closed.
        time_in_force="gtc" if is_crypto else "day",
        reference_price=view.last_price if view is not None else None,
    )

    # A close for the whole position is already working — the earlier press, or
    # one sent while the market was shut and still resting for the open. Nothing
    # further to send: the working order holds the shares, so a duplicate is
    # refused 403, and the operator asked for a closed position either way.
    if _close_is_working(broker, trade_symbol):
        overrides.mark_closed(trade_symbol, reason=f"{side} {quantity:g} working")
        return OrderOutcome(
            status="submitted",
            warnings=[
                f"a close for {trade_symbol} is already working at the broker — "
                "it fills when the market opens, and the bot stands down from it until then"
            ],
            mode=book["account"].mode,
        )

    # The resting legs come off *before* the sell, not after: at Alpaca an open
    # sell order holds the shares, so a full-size sell placed while a stop is
    # resting is answered 403 "insufficient qty available for order" — the same
    # reason the manager cancels first on its own exits. A stop that fired
    # during the gap would also sell the position twice. If the sell then
    # fails, the manager re-arms the protection on its next tick, and a naked
    # minute beats a close that cannot be sent at all.
    protection.clear_exit_orders(broker, trade_symbol)

    try:
        fill = broker.place_order(order)
    except BrokerUnavailable as exc:
        logger.warning("manual close of %s failed: %s", symbol, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        # Either way the book may have moved (or the cache may be stale).
        broker_book.invalidate()

    warnings: list[str] = []
    flat = protection.position_is_closed(broker, trade_symbol)
    if fill.status is OrderStatus.REJECTED and not flat:
        # The venue refused the order outright: nothing is queued, the position
        # is untouched, so the bot has to carry on managing it.
        warnings.append(
            "the venue rejected the close"
            + (f" ({fill.reason})" if fill.reason else "")
            + " — the position is unchanged"
        )
    else:
        # The operator's decision stands the bot down from the moment the order
        # is live at the venue, not from the moment it fills. A close sent while
        # the market is shut rests until the open and the position stays on the
        # book for that whole stretch — waiting for the fill is how the loop
        # bought XRP back three times in the half hour after the operator sold
        # it, 170 units out and 156 back in.
        block = overrides.mark_closed(
            trade_symbol,
            reason=f"{side} {quantity:g} @ {fill.fill_price:g}" if flat else f"{side} {quantity:g} working",
        )
        if flat:
            # The plan outlives the position otherwise, and would re-arm a stop
            # against nothing on the manager's next tick.
            exit_plan.clear(trade_symbol)
            logger.info(
                "operator closed %s (%s %g); bot stands down until %s",
                trade_symbol,
                side,
                quantity,
                time.strftime("%H:%M UTC", time.gmtime(block.until)),
            )
        else:
            logger.info(
                "operator closing %s (%s %g, order %s); bot stands down until %s",
                trade_symbol,
                side,
                quantity,
                fill.status.value,
                time.strftime("%H:%M UTC", time.gmtime(block.until)),
            )
            # Still held: the order is resting (market shut), or it only partly
            # filled. Say so, because the screen will show the position still
            # there — but the stand-down is already in force, so the loop cannot
            # buy the name back while the sell waits for the open.
            warnings.append(
                f"position still open — order {fill.status.value}"
                + (f" ({fill.reason})" if fill.reason else "")
                + f"; the bot stands down from {trade_symbol} from now"
            )

    return OrderOutcome(
        status="submitted",
        warnings=warnings,
        mode=book["account"].mode,
        order_value=round(fill.quantity * fill.fill_price, 2),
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


@router.get("/blocks")
def operator_blocks() -> dict:
    """Symbols closed by hand that the bot is currently standing down from.

    The screen shows these so a name the bot is no longer buying reads as the
    operator's own decision rather than as a broken loop.
    """
    return {"blocks": [b.as_dict() for b in overrides.blocks()]}


@router.delete("/blocks/{symbol}")
def release_block(symbol: str) -> dict:
    """Let the bot trade `symbol` again before its stand-down expires.

    `symbol` is the bare form `/blocks` returns ("DOGEUSD"), which is what the
    dashboard sends: a pair written with a slash cannot ride in a path segment,
    because the slash is decoded before the route is matched.
    """
    released = overrides.clear(symbol)
    logger.info("operator released the close block on %s (was active: %s)", symbol, released)
    return {"released": released, "symbol": symbol}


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
    # `owned`: the gate that refuses a sell for more than is held has to see a
    # holding whose exit is resting, or it would happily sell it twice.
    held = next((p for p in book["owned"] if p.symbol == symbol), None)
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

    # A manual sell that empties the position must not leave its stop behind,
    # and — exactly like the one-click close — it must not be bought straight
    # back on the next cycle: a full exit through the ticket stands the loop
    # down from the symbol too.
    if body.side == "sell" and fill.quantity > 0:
        try:
            broker = get_broker()
            protection.tidy_after_close(broker, symbol)
            if protection.position_is_closed(broker, symbol):
                overrides.mark_closed(
                    symbol, reason=f"sell {fill.quantity:g} @ {fill.fill_price:g}"
                )
            elif fill.status is OrderStatus.ACCEPTED and _close_is_working(broker, symbol):
                # Accepted, not filled: the market is shut and this sell rests
                # for the open. The position is still on the book, but the exit
                # is decided — so the loop stands down from it now rather than
                # at the fill, which may be hours away.
                overrides.mark_closed(symbol, reason=f"sell {fill.quantity:g} working")
        except BrokerUnavailable:
            logger.warning("could not tidy protective stops for %s", symbol)

    # Buying the name back by hand is the operator asking for it to be in the
    # book again; a stand-down left over from an earlier close would otherwise
    # veto the bot's next entry on it.
    if body.side == "buy":
        overrides.clear(symbol)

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

