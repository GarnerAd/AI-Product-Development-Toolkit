"""Marked-to-market view of the broker book.

The broker is the source of truth for *what* is held and for cash; the live
price cache is the source of truth for *what it is worth right now*. This
module joins the two so the terminal can show an equity figure and P/L that
move between Alpaca's own 30-second account polls.

Caching matters here: `get_positions` and `get_orders` are REST calls, and the
browser asks for this data on every WebSocket tick. Snapshots are reused for a
couple of seconds, and `invalidate()` is called after anything that changes the
book (an order, a fill).

Two rows the venue still reports are *not* positions on offer, and the screen
must not make the operator press a button against either of them:

* **dust** — a fully sold crypto position leaves a billionth behind, and a
  quantity the venue's eight decimals cannot even quote is not a holding.
* **a position with a working exit** — press CLOSE with the US market shut and
  the sell is accepted and rests until the open, hours later. The shares are
  spoken for and the position is gone as far as the operator is concerned, so
  it leaves the list the moment the order covers it, while its value stays in
  the account figures until the fill actually moves the cash.
"""
from __future__ import annotations

import logging
import threading
import time

from ..brokers.base import BrokerUnavailable, get_broker
from ..schemas.agent import CONTRACT_MULTIPLIER, is_option_symbol
from ..schemas.broker import AccountView, OrderView, PositionView
from .market_data.alpaca_stream import get_live_quote_cache
from .protection import DUST_QTY, bare_symbol, working_close_coverages

logger = logging.getLogger(__name__)

SNAPSHOT_TTL = 2.0
ORDERS_TTL = 5.0
# The same tolerance the manager and the close route use: a quantity truncated
# to the venue's precision leaves a few billionths short of the whole, which is
# not a position still partly unsold.
CLOSE_COVERED_TOLERANCE = 1e-4

_lock = threading.Lock()
_snapshot: tuple[float, dict] | None = None
_orders: dict[tuple[str, int], tuple[float, list[OrderView]]] = {}


def invalidate() -> None:
    """Drop cached book state after a fill, cancel, or placed order."""
    global _snapshot
    with _lock:
        _snapshot = None
        _orders.clear()


def _build_snapshot() -> dict:
    broker = get_broker()
    account = broker.get_account()
    positions = broker.get_positions()
    quotes = get_live_quote_cache().snapshot()
    # Market sells already working at the venue: the operator's close, or an
    # exit the loop sent. One order read for the whole book; an unreadable order
    # list is not an exit, so every position stays on offer.
    closing = working_close_coverages(broker) or {}

    # Everything the account still owns, for the account's own figures.
    owned: list[PositionView] = []
    # What the screen shows as a position on offer. It differs from `owned` only
    # for a holding whose exit is already working at the venue.
    shown: list[PositionView] = []
    for pos in positions:
        if abs(pos.quantity) <= DUST_QTY:
            continue
        # The venue quotes a contract per share but values the position in
        # dollars: 100 shares' worth per contract. Every per-contract figure
        # below multiplies by this, and the share side multiplies by 1.
        multiplier = CONTRACT_MULTIPLIER if is_option_symbol(pos.symbol) else 1.0
        quote = quotes.get(pos.symbol.upper())
        if quote is not None:
            last_price = quote.price
            source = "live"
        else:
            # No streamed print for this symbol yet: fall back to the broker's
            # own valuation rather than inventing a price. The dividing out of
            # the multiplier is what keeps `last_price` on the same per-share
            # basis as `avg_entry_price` — without it a contract's P/L came out
            # a hundred times too large, and always positive.
            last_price = pos.market_value / (pos.quantity * multiplier)
            source = "broker"

        market_value = last_price * pos.quantity * multiplier
        cost_basis = pos.avg_entry_price * abs(pos.quantity) * multiplier
        unrealized_pl = (last_price - pos.avg_entry_price) * pos.quantity * multiplier
        view = PositionView(
            symbol=pos.symbol,
            quantity=round(pos.quantity, 6),
            avg_entry_price=round(pos.avg_entry_price, 4),
            last_price=round(last_price, 4),
            market_value=round(market_value, 2),
            unrealized_pl=round(unrealized_pl, 2),
            unrealized_pl_pct=round(unrealized_pl / cost_basis * 100.0, 2) if cost_basis else 0.0,
            day_change_pct=round(quote.change_pct, 3) if quote is not None else None,
            price_source=source,
            asset_class=pos.asset_class,
        )
        owned.append(view)
        covered = closing.get(bare_symbol(pos.symbol), 0.0)
        if covered < abs(pos.quantity) * (1.0 - CLOSE_COVERED_TOLERANCE):
            # Nothing working against it, or only part of it: still a position.
            # Anything the market sell does cover is already sold as far as the
            # operator is concerned, and a row with a CLOSE button on it invites
            # the second press that the venue answers 403.
            shown.append(view)

    positions_value = round(sum(v.market_value for v in owned), 2)

    # Only present a marked figure as the account equity when every position
    # has a live print; otherwise pass the broker's number through unchanged.
    if owned and all(v.price_source == "live" for v in owned):
        equity = account.cash + positions_value
        source = "mtm"
    else:
        equity = account.equity
        source = "broker"
        if not owned:
            positions_value = 0.0

    day_pl = None
    day_pl_pct = None
    if account.last_equity:
        day_pl = round(equity - account.last_equity, 2)
        day_pl_pct = round(day_pl / account.last_equity * 100.0, 3)

    account_view = AccountView(
        equity=round(equity, 2),
        cash=round(account.cash, 2),
        buying_power=round(account.buying_power, 2),
        last_equity=round(account.last_equity, 2) if account.last_equity else None,
        day_pl=day_pl,
        day_pl_pct=day_pl_pct,
        positions_value=positions_value,
        currency=account.currency,
        crypto_status=account.crypto_status,
        mode="live" if getattr(broker, "live_enabled", False) else "paper",
        broker=broker.name,
        connected=True,
        source=source,
        as_of=time.time(),
    )
    return {"account": account_view, "positions": shown, "owned": owned}


def snapshot(force: bool = False) -> dict:
    """Return ``{"account": AccountView, "positions": [PositionView], "owned": [...]}``.

    `positions` is what is *on offer* — the rows a CLOSE button belongs on —
    which leaves out dust and anything a working market sell already covers.
    `owned` is every holding the account still has value in, so the account
    figures and the risk gate's exposure stay exact while an exit rests.

    Raises `BrokerUnavailable` when the broker cannot answer, so callers can
    distinguish "no book" from "empty book".
    """
    global _snapshot
    now = time.monotonic()
    with _lock:
        if not force and _snapshot is not None and now - _snapshot[0] < SNAPSHOT_TTL:
            return _snapshot[1]

    book = _build_snapshot()
    with _lock:
        _snapshot = (time.monotonic(), book)
    return book


def account_view() -> AccountView:
    return snapshot()["account"]


def position_views() -> list[PositionView]:
    return snapshot()["positions"]


def order_views(status: str = "all", limit: int = 50) -> list[OrderView]:
    """Recorded orders, newest first, cached briefly."""
    key = (status, limit)
    now = time.monotonic()
    with _lock:
        cached = _orders.get(key)
        if cached is not None and now - cached[0] < ORDERS_TTL:
            return cached[1]

    broker = get_broker()
    try:
        rows = broker.get_orders(status=status, limit=limit)
    except BrokerUnavailable:
        raise
    except Exception:  # noqa: BLE001 — order history must never break the screen
        logger.exception("could not read order history")
        return []

    views = [
        OrderView(
            id=row.id,
            symbol=row.symbol,
            side=row.side,
            quantity=row.quantity,
            filled_quantity=row.filled_quantity,
            type=row.type,
            time_in_force=row.time_in_force,
            status=row.status,
            filled_avg_price=row.filled_avg_price,
            submitted_at=row.submitted_at,
            filled_at=row.filled_at,
            source=broker.name,
        )
        for row in rows
    ]
    with _lock:
        _orders[key] = (time.monotonic(), views)
    return views
