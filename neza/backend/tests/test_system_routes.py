"""`/api/system/broker/health` has to mean what it says.

`last_checked_at` was written once, in the lifespan, and never again — the
endpoint reported a check hours old beside an account the dashboard had read a
second earlier, which reads as a stale broker connection that is not stale.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from app.api.routes.system import _ACCOUNT_TTL, broker_health, meta
from app.brokers import PaperBroker


def _state(broker, checked_at: float) -> SimpleNamespace:
    return SimpleNamespace(
        broker=broker,
        stream=None,
        market_data_stream=None,
        broker_connected=True,
        live_trading_enabled=False,
        broker_account={"cash": 1.0, "equity": 1.0, "buying_power": 1.0},
        broker_checked_at=checked_at,
    )


def _request(state: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def test_mode_reports_the_switch_not_the_permission() -> None:
    """TRADING_MODE=LIVE only *permits* live; the switch says what is in play.

    The header read LIVE off TRADING_MODE while every order still went to the
    paper host — on a phone that is the one word you look at.
    """
    def state(live: bool) -> SimpleNamespace:
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(live_trading_enabled=live)))

    assert meta(state(False))["mode"] == "PAPER"
    assert meta(state(True))["mode"] == "LIVE"

    health = broker_health(_request(_state(PaperBroker(initial_cash=1.0), checked_at=time.time())))
    assert health["mode"] == "PAPER"


def test_a_stale_account_is_re_read_on_the_health_call() -> None:
    broker = PaperBroker(initial_cash=1234.0)
    state = _state(broker, checked_at=time.time() - 3600)

    payload = broker_health(_request(state))

    assert payload["account"]["cash"] == 1234.0
    assert payload["last_checked_at"] > time.time() - 5


def test_a_fresh_check_is_not_repeated_on_every_call() -> None:
    calls: list[int] = []

    class _Counting(PaperBroker):
        def get_account(self):
            calls.append(1)
            return super().get_account()

    state = _state(_Counting(initial_cash=10.0), checked_at=time.time())

    broker_health(_request(state))
    broker_health(_request(state))

    assert calls == [], "a snapshot inside the TTL is served as it is"


def test_a_broker_that_cannot_answer_keeps_the_last_check() -> None:
    """A failed re-read must not be reported as a fresh one."""

    class _Down(PaperBroker):
        def get_account(self):
            raise RuntimeError("alpaca unavailable")

    stale = time.time() - 3600
    state = _state(_Down(initial_cash=10.0), checked_at=stale)

    payload = broker_health(_request(state))

    assert payload["last_checked_at"] == stale
    assert payload["account"]["cash"] == 1.0


def test_the_ttl_is_short_enough_to_be_a_health_signal() -> None:
    assert _ACCOUNT_TTL <= 60.0
