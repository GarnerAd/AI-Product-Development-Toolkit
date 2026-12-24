"""Unit tests for the kill-switch control service."""
from __future__ import annotations

import pytest

from app.db import init_db
from app.services.control import activate_kill_switch, is_kill_switch_active, reset_kill_switch


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def test_kill_switch_activate_and_reset() -> None:
    assert not is_kill_switch_active()
    result = activate_kill_switch("test")
    assert result["active"] is True
    assert is_kill_switch_active()
    reset = reset_kill_switch()
    assert reset["active"] is False
    assert not is_kill_switch_active()


def test_kill_switch_can_skip_broker_liquidation(monkeypatch: pytest.MonkeyPatch) -> None:
    """`flatten=False` arms the flag without liquidating the account."""
    import app.services.control as control

    calls = {"cancelled": 0, "flattened": 0}

    class _Broker:
        def is_available(self) -> bool:
            return True

        def cancel_all_orders(self) -> int:
            calls["cancelled"] += 1
            return 3

        def close_all_positions(self) -> int:
            calls["flattened"] += 1
            return 2

    monkeypatch.setattr(control, "get_broker", lambda: _Broker())

    result = activate_kill_switch("test", flatten=False)

    assert result["active"] is True
    assert result["cancelled_orders"] == 0
    assert result["flattened_positions"] == 0
    assert calls == {"cancelled": 0, "flattened": 0}


def test_kill_switch_flattens_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.control as control

    class _Broker:
        def is_available(self) -> bool:
            return True

        def cancel_all_orders(self) -> int:
            return 3

        def close_all_positions(self) -> int:
            return 2

    monkeypatch.setattr(control, "get_broker", lambda: _Broker())

    result = activate_kill_switch("test")

    assert result["cancelled_orders"] == 3
    assert result["flattened_positions"] == 2