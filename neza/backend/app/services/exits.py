"""Book protective-stop fills into the trade log.

A stop that triggers at the broker closes the position without the agent
observing it: the loop only sees orders it placed. Left alone, the trade log
shows an entry with no matching exit, and the daily-loss accounting is short by
the realised loss.

Each order id is recorded once, in the persistent flag table, so a reconciliation
that runs every loop cannot double-book.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from ..brokers.base import Broker, BrokerUnavailable
from .flags import get_flag, set_flag

logger = logging.getLogger(__name__)

_FLAG_PREFIX = "exit_recorded:"
_STOP_TYPES = {"stop", "stop_limit"}


def _parse_ts(value) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def _write_trade(order) -> bool:
    try:
        from ..db import get_session
        from ..db.models import Trade

        session = get_session()
        try:
            session.add(
                Trade(
                    run_id="protective_stop",
                    ts=_parse_ts(order.filled_at or order.submitted_at),
                    symbol=order.symbol,
                    side=order.side,
                    strategy="protective_stop",
                    quantity=order.filled_quantity,
                    price=order.filled_avg_price or 0.0,
                    stop_loss=None,
                    decision_json=json.dumps({"order_id": order.id, "type": order.type}),
                )
            )
            session.commit()
        finally:
            session.close()
        return True
    except Exception:  # noqa: BLE001
        logger.exception("could not record protective-stop exit %s", order.id)
        return False


def record_stop_exits(broker: Broker) -> int:
    """Write a trade row for every filled stop not yet booked. Returns the count."""
    try:
        closed = broker.get_orders(status="closed", limit=200)
    except BrokerUnavailable:
        return 0
    except Exception:  # noqa: BLE001
        logger.warning("could not list closed orders for exit reconciliation", exc_info=True)
        return 0

    recorded = 0
    for order in closed:
        if order.type not in _STOP_TYPES or not order.filled_quantity:
            continue
        flag = f"{_FLAG_PREFIX}{order.id}"
        if get_flag(flag) is not None:
            continue
        if _write_trade(order):
            set_flag(flag, "1")
            recorded += 1

    if recorded:
        logger.info("recorded %d protective-stop exit(s)", recorded)
    return recorded
