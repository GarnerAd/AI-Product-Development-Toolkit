"""Symbols the operator has closed by hand, and how long the bot stands down.

A close pressed on the dashboard is a decision the loop cannot otherwise see.
Left unrecorded, the next cycle reads the same signal, finds nothing held and
buys the name straight back: the button would look broken and the operator
would be trading against their own bot. So a manual close writes a timed
block — a persisted flag, the same place the exit plans live — and the entry
search skips the symbol until it expires. A manual BUY clears it, because
buying the name back is the operator saying they want it in the book again.

Timed rather than permanent on purpose: the block is "not now", not "never",
and a symbol nothing remembers is the state the loop was built for. `0`
minutes disables the stand-down entirely.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass

from .exit_plan import bare
from .flags import get_flag, set_flag

logger = logging.getLogger(__name__)

BLOCK_PREFIX = "operator_closed:"
# Part of a day: long enough to outlast the US session a share was closed in,
# so an overnight crypto loop does not buy back what a human just sold.
DEFAULT_BLOCK_MINUTES = 480.0


@dataclass(frozen=True)
class Block:
    """One stand-down: which symbol, until when, and why it was closed."""

    symbol: str
    until: float       # epoch seconds
    closed_at: float   # epoch seconds
    reason: str = "closed by hand"

    def as_dict(self) -> dict:
        return asdict(self)


def _key(symbol: str) -> str:
    """Flags are keyed like exit plans, so a plan and its block agree."""
    return BLOCK_PREFIX + bare(symbol)


def key(symbol: str) -> str:
    """The comparison key: "DOGE/USD" and "DOGEUSD" are one name.

    Exposed so a caller holding a batch of blocks can match a proposal against
    them without asking the store once per symbol.
    """
    return bare(symbol)


def _default_minutes() -> float:
    """Stand-down length from settings, falling back to the built-in default.

    Settings can be unreadable (a test with no environment, a broken `.env`);
    a missing knob must not turn a close into a silent re-entry, so the
    fallback is the real value rather than zero.
    """
    try:
        from ..config import get_settings

        return float(get_settings().manual_close_block_minutes)
    except Exception:  # noqa: BLE001 — the block must survive a bad config
        logger.debug("could not read manual_close_block_minutes; using default", exc_info=True)
        return DEFAULT_BLOCK_MINUTES


def _read(symbol: str) -> dict | None:
    raw = get_flag(_key(symbol))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("unreadable operator block for %s; treating as absent", symbol)
        return None


def mark_closed(
    symbol: str,
    *,
    reason: str = "closed by hand",
    minutes: float | None = None,
    now: float | None = None,
) -> Block:
    """Record that a human closed `symbol`; entries are skipped until it expires."""
    at = time.time() if now is None else now
    span = _default_minutes() if minutes is None else float(minutes)
    block = Block(symbol=bare(symbol), until=at + span * 60.0, closed_at=at, reason=reason)
    set_flag(_key(symbol), json.dumps(block.as_dict()))
    logger.info("operator closed %s; bot stands down from it for %g min", symbol, span)
    return block


def block_for(symbol: str, *, now: float | None = None) -> Block | None:
    """The active block on `symbol`, or None when there is none (or it expired)."""
    raw = _read(symbol)
    if raw is None:
        return None
    at = time.time() if now is None else now
    try:
        block = Block(**raw)
    except TypeError:
        logger.warning("malformed operator block for %s; ignoring it", symbol)
        return None
    return block if block.until > at else None


def is_blocked(symbol: str, *, now: float | None = None) -> bool:
    return block_for(symbol, now=now) is not None


def blocks(*, now: float | None = None) -> list[Block]:
    """Every active stand-down, soonest-expiring last — for the dashboard."""
    from ..db import get_session
    from ..db.models import SystemFlag

    at = time.time() if now is None else now
    out: list[Block] = []
    try:
        session = get_session()
        try:
            rows = (
                session.query(SystemFlag)
                .filter(SystemFlag.name.like(BLOCK_PREFIX + "%"))
                .all()
            )
            for row in rows:
                if not row.value:
                    continue
                try:
                    block = Block(**json.loads(row.value))
                except (ValueError, TypeError):
                    continue
                if block.until > at:
                    out.append(block)
        finally:
            session.close()
    except Exception:  # noqa: BLE001 — an unreadable store must not break the screen
        logger.warning("could not list operator blocks", exc_info=True)
    return sorted(out, key=lambda b: b.until)


def clear(symbol: str, *, now: float | None = None) -> bool:
    """Drop the block on `symbol`. True when one was actually standing."""
    active = block_for(symbol, now=now) is not None
    set_flag(_key(symbol), "")
    return active
