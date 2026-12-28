"""Clearing protective stops when a position goes away.

A resting `stop_limit` is an independent order, not a property of the position.
Closing the position does not cancel it: the leftover will sit at the broker
trying to sell something that no longer exists, and on a venue that allows it,
could open a short. Every path that can flatten a position has to tidy up —
the agent selling out, and the manual ticket.

This works off what the venue reports as open, not off what we believe we
placed, so it is instrument-agnostic by construction: an option contract has no
resting legs (both brokers refuse to place one), the sweep finds nothing to
cancel, and an OCC symbol compares equal to itself through `bare_symbol`.
"""
from __future__ import annotations

import logging

from ..brokers.base import Broker, BrokerUnavailable

logger = logging.getLogger(__name__)

# Below this a quantity is residue, not a position. A fully sold crypto position
# leaves a sliver behind — 1e-09, 7e-09, 9e-09 were all sitting in one book — and
# Alpaca's qty field truncates to eight decimals, so an order for any of them is
# sent as "0" and answered 422 "qty must be > 0". Dust cannot be sold at any
# price, holds no value (a hundredth of a cent of BTC), and yet it showed as a
# row of the book whose CLOSE button answered 502 while the position manager
# armed a stop against it every cycle. Everything compares against this one
# value, inclusively, so no two callers disagree about whether dust exists.
DUST_QTY = 1e-8

# Alpaca supports `stop` for some asset classes and `stop_limit` for crypto;
# both are protective legs we may have placed.
_STOP_TYPES = {"stop", "stop_limit"}
# Profit legs are plain limits. Both have to be swept when a position closes:
# a leftover sell of either kind is an orphan that can open a short, and it
# also blocks the next entry on the same symbol with a wash-trade rejection.
_EXIT_TYPES = _STOP_TYPES | {"limit"}


def bare_symbol(symbol: str) -> str:
    """Compare symbols across conventions: Alpaca says ETHUSD, we say ETH/USD."""
    return symbol.replace("/", "").upper()


def position_is_closed(broker: Broker, symbol: str) -> bool:
    """True when nothing of `symbol` is held. Errs towards False (keep the stop)."""
    try:
        positions = broker.get_positions()
    except Exception:  # noqa: BLE001 — never cancel a stop on an unknown book
        return False
    bare = bare_symbol(symbol)
    return not any(
        bare_symbol(p.symbol) == bare and abs(p.quantity) > DUST_QTY for p in positions
    )


def working_close_coverages(broker: Broker) -> dict[str, float] | None:
    """Bare symbol → quantity of *market* sells working, from one order read.

    The batch form of `working_close_coverage`, for a caller that is already
    holding the whole book: the broker book asks this about every position it is
    about to show, and one REST call per row would be one too many. None means
    the venue could not be asked, which is not the same as "nothing is working".
    """
    try:
        orders = broker.get_orders(status="open", limit=200)
    except BrokerUnavailable:
        return None
    except Exception:  # noqa: BLE001 — an unreadable book is not a known exit
        logger.warning("could not list open orders while looking for a working close", exc_info=True)
        return None
    cover: dict[str, float] = {}
    for order in orders:
        if order.type != "market" or order.side != "sell":
            continue
        bare = bare_symbol(order.symbol)
        cover[bare] = cover.get(bare, 0.0) + float(getattr(order, "quantity", 0.0) or 0.0)
    return cover


def working_close_coverage(broker: Broker, symbol: str) -> float | None:
    """Quantity of *market* closing orders working for `symbol`; None if unknown.

    A market sell is an unconditional exit: a position with one covering it is
    already on its way out, whatever the fill has not yet shown. A limit sell is
    not — that is the take-profit, and it leaves the whole downside open, so it
    must never count here.

    This is the question both the close button and the manager have to ask.
    Alpaca holds every share a resting sell covers, so while an exit is working
    the venue answers a second sell — or a stop for the same shares — with 403
    "insufficient qty available for order". Four positions logged exactly that
    once a minute for an hour and a half after the operator closed them while
    the market was shut.
    """
    cover = working_close_coverages(broker)
    if cover is None:
        return None
    return cover.get(bare_symbol(symbol), 0.0)


def _cancel_matching(broker: Broker, symbol: str, types: set[str], *, side: str | None = None) -> int:
    try:
        open_orders = broker.get_orders(status="open", limit=200)
    except BrokerUnavailable:
        return 0
    except Exception:  # noqa: BLE001
        logger.warning("could not list open orders while clearing exits", exc_info=True)
        return 0

    bare = bare_symbol(symbol)
    cancelled = 0
    for order in open_orders:
        if bare_symbol(order.symbol) != bare or order.type not in types:
            continue
        if side is not None and order.side != side:
            continue
        try:
            if broker.cancel_order(order.id):
                cancelled += 1
        except BrokerUnavailable:
            logger.warning("could not cancel exit order %s", order.id)

    return cancelled


def clear_protective_stops(broker: Broker, symbol: str) -> int:
    """Cancel resting stop orders for `symbol`; returns how many were cancelled."""
    cancelled = _cancel_matching(broker, symbol, _STOP_TYPES)
    if cancelled:
        logger.info("cancelled %d protective stop(s) for %s", cancelled, symbol)
    return cancelled


def clear_exit_orders(broker: Broker, symbol: str) -> int:
    """Cancel every resting exit leg (stop *and* profit target) for `symbol`.

    Used when a position is replaced rather than closed — trailing a stop or
    resizing after a partial — because the old legs quote the old quantity and
    the old price. Selling is the only side we place, so a limit sell here is
    our own take-profit and never someone's entry.
    """
    cancelled = _cancel_matching(broker, symbol, _EXIT_TYPES, side="sell")
    if cancelled:
        logger.info("cancelled %d exit order(s) for %s", cancelled, symbol)
    return cancelled


def tidy_after_close(broker: Broker, symbol: str) -> int:
    """Cancel orphaned exit legs only when the position is genuinely gone."""
    if not position_is_closed(broker, symbol):
        return 0
    return clear_exit_orders(broker, symbol)
