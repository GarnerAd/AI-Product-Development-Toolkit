"""Route-level tests for the manual order endpoint.

These call the handler function directly with a paper broker and a stubbed book,
so the real gate and the real route logic run without touching Alpaca.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api.routes import broker as broker_routes
from app.brokers import PaperBroker
from app.brokers.base import BrokerOrder
from app.schemas.agent import Order, Side
from app.schemas.broker import AccountView, OrderRequest, PositionView
from app.services import broker_book


def _account(mode: str = "paper", equity: float = 1000.0, bp: float = 1000.0) -> AccountView:
    return AccountView(
        equity=equity,
        cash=bp,
        buying_power=bp,
        crypto_status="ACTIVE",
        mode=mode,
        broker="paper",
        connected=True,
    )


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    account: AccountView | None = None,
    positions: list[PositionView] | None = None,
    price: float | None = 100.0,
    kill: bool = False,
    market_open: bool = True,
) -> PaperBroker:
    broker = PaperBroker(initial_cash=1000.0)
    monkeypatch.setattr(broker_routes, "get_broker", lambda: broker)
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: {
            "account": account or _account(),
            "positions": positions or [],
            # Nothing in a test book has an exit working: held == on offer.
            "owned": positions or [],
        },
    )
    monkeypatch.setattr(broker_routes, "_last_price", lambda symbol: price)
    monkeypatch.setattr(broker_routes, "is_kill_switch_active", lambda: kill)
    monkeypatch.setattr(broker_routes, "_us_equities_open", lambda: market_open)
    broker_book.invalidate()
    return broker


def test_selling_more_than_held_is_blocked_and_never_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = _setup(monkeypatch)

    outcome = broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="sell", quantity=5.0, override=True)
    )

    assert outcome.status == "blocked"
    assert any("cannot sell" in b for b in outcome.blockers)
    assert outcome.fill is None
    assert broker.get_orders() == [], "a blocked order must not reach the broker"


def test_warnings_require_confirmation_then_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One NVDA at $100 is 10% of a $1000 book, so it must be confirmed."""
    _setup(monkeypatch)
    request = dict(symbol="NVDA", side="buy", quantity=1.0, stop_loss=95.0)

    first = broker_routes.place_order(OrderRequest(**request))

    assert first.status == "needs_confirmation"
    assert first.fill is None
    assert any("of equity" in w for w in first.warnings)

    second = broker_routes.place_order(OrderRequest(**request, override=True))

    assert second.status == "submitted"
    assert second.overridden is True
    assert second.fill is not None
    assert second.fill.status == "filled"
    assert second.fill.symbol == "NVDA"


def test_clean_order_submits_without_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup(monkeypatch)

    outcome = broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="buy", quantity=0.1, stop_loss=95.0)
    )

    assert outcome.status == "submitted"
    assert outcome.overridden is False
    assert outcome.fill is not None


def test_kill_switch_cannot_be_overridden(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _setup(monkeypatch, kill=True)

    outcome = broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="buy", quantity=0.1, stop_loss=95.0, override=True)
    )

    assert outcome.status == "blocked"
    assert any("kill switch" in b for b in outcome.blockers)
    assert broker.get_orders() == []


def test_live_mode_promotes_warnings_to_blockers(monkeypatch: pytest.MonkeyPatch) -> None:
    """With real money a warning that cannot be overridden is a refusal."""
    broker = _setup(monkeypatch, account=_account(mode="live"))

    outcome = broker_routes.place_order(
        OrderRequest(symbol="NVDA", side="buy", quantity=1.0, stop_loss=95.0, override=True)
    )

    assert outcome.status == "blocked"
    assert outcome.fill is None
    assert broker.get_orders() == []


def test_no_price_blocks_instead_of_guessing(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup(monkeypatch, price=None)

    outcome = broker_routes.place_order(OrderRequest(symbol="GOOG", side="buy", quantity=1.0))

    assert outcome.status == "blocked"
    assert any("no usable price" in b for b in outcome.blockers)


def test_cancel_route_cancels_an_open_order(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _setup(monkeypatch)
    broker._orders.append(
        BrokerOrder(id="o-open", symbol="NVDA", side="buy", quantity=1.0, status="accepted")
    )

    result = broker_routes.cancel_order("o-open")

    assert result == {"cancelled": True, "order_id": "o-open"}
    assert broker.get_orders()[0].status == "canceled"


def test_cancel_unknown_order_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup(monkeypatch)

    with pytest.raises(HTTPException) as excinfo:
        broker_routes.cancel_order("does-not-exist")

    assert excinfo.value.status_code == 404


def test_cancel_refuses_an_already_filled_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """A filled order is final; reporting success would be a lie."""
    broker = _setup(monkeypatch)
    broker.place_order(Order(symbol="NVDA", side=Side.BUY, quantity=1.0, reference_price=100.0))
    order_id = broker.get_orders()[0].id

    with pytest.raises(HTTPException) as excinfo:
        broker_routes.cancel_order(order_id)

    assert excinfo.value.status_code == 404
