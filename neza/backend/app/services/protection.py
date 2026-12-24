"""Clearing protective stops when a position goes away.

A resting `stop_limit` is an independent order, not a property of the position.
Closing the position does not cancel it: the leftover will sit at the broker
trying to sell something that no longer exists, and on a venue that allows it,
could open a short. Every path that can flatten a position has to tidy up —
the agent selling out, and the manual ticket.
"""
from __future__ import annotations

import logging

from ..brokers.base import Broker, BrokerUnavailable

logger = logging.getLogger(__name__)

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
        bare_symbol(p.symbol) == bare and abs(p.quantity) > 1e-9 for p in positions
    )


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
