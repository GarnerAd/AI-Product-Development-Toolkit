"""Kill switch: a persisted flag that cancels orders and flattens positions.

Activation is triggered from the dashboard button or the API. An external file
flag (default `kill.flag` in the working directory, override `NEZA_KILL_FILE`)
is also honoured so an operator can halt the bot out-of-band.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from ..brokers import get_broker
from ..db import get_session
from ..db.models import SystemFlag
from .alerts.notify import notify

_FLAG = "kill_switch"


def _file_flag_path() -> str:
    return os.environ.get("NEZA_KILL_FILE", os.path.join(os.getcwd(), "kill.flag"))


def is_kill_switch_active() -> bool:
    if os.path.exists(_file_flag_path()):
        return True
    session = get_session()
    try:
        flag = session.get(SystemFlag, _FLAG)
        return bool(flag and flag.value == "true")
    finally:
        session.close()


def activate_kill_switch(reason: str = "manual", *, flatten: bool = True) -> dict:
    """Halt trading: persist the flag, then cancel orders and flatten positions.

    ``flatten=False`` sets the flag without touching the broker, so callers such
    as the smoke test can exercise the switch without liquidating a paper
    account (Alpaca turns "close all positions" into market sells).
    """
    session = get_session()
    try:
        flag = session.get(SystemFlag, _FLAG)
        now = datetime.now(timezone.utc)
        if flag is None:
            session.add(SystemFlag(name=_FLAG, value="true", set_at=now))
        else:
            flag.value = "true"
            flag.set_at = now
        session.commit()
    finally:
        session.close()

    cancelled = 0
    flattened = 0
    errors: list[str] = []
    if flatten:
        broker = get_broker()
        if broker.is_available():
            # Each step is isolated: a failed cancel must not stop the flatten,
            # and neither failure may hide the flag already set above.
            try:
                cancelled = broker.cancel_all_orders()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"cancel_all_orders: {exc}")
            try:
                flattened = broker.close_all_positions()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"close_all_positions: {exc}")

    summary = f"reason={reason} · cancelled {cancelled} orders, flattened {flattened} positions"
    if errors:
        summary += " · ERRORS: " + "; ".join(errors)
    notify("kill_switch_activated", summary)
    return {
        "active": True,
        "cancelled_orders": cancelled,
        "flattened_positions": flattened,
        "reason": reason,
        "errors": errors,
    }


def reset_kill_switch() -> dict:
    session = get_session()
    flag = session.get(SystemFlag, _FLAG)
    if flag is not None:
        flag.value = "false"
        flag.set_at = datetime.now(timezone.utc)
    session.commit()
    session.close()

    path = _file_flag_path()
    if os.path.exists(path):
        os.remove(path)
    notify("kill_switch_reset", "trading re-enabled")
    return {"active": False}