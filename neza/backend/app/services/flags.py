"""Tiny wrapper over the persistent SystemFlag table.

Flags survive restarts, which is what makes them suitable for things that must
not be recomputed from scratch: the equity high-water mark behind the drawdown
halt, and the record of which protective-stop fills have already been booked.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


def get_flag(name: str) -> str | None:
    try:
        from ..db import get_session
        from ..db.models import SystemFlag

        session = get_session()
        try:
            row = session.get(SystemFlag, name)
            return row.value if row is not None else None
        finally:
            session.close()
    except Exception:  # noqa: BLE001 — a flag must never break the caller
        logger.debug("could not read flag %s", name, exc_info=True)
        return None


def set_flag(name: str, value: str) -> None:
    try:
        from ..db import get_session
        from ..db.models import SystemFlag

        session = get_session()
        try:
            row = session.get(SystemFlag, name)
            if row is None:
                row = SystemFlag(name=name, value=value)
                session.add(row)
            else:
                row.value = value
            row.set_at = datetime.now(timezone.utc)
            session.commit()
        finally:
            session.close()
    except Exception:  # noqa: BLE001
        logger.debug("could not write flag %s", name, exc_info=True)
