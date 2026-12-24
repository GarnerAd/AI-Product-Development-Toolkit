"""Unit tests for the Alpaca order mapping (no network calls)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.brokers import alpaca as alpaca_module
from app.brokers.alpaca import AlpacaBroker
from app.brokers.base import BrokerUnavailable
from app.config import Settings
from app.schemas.agent import Order, OrderStatus, Side


def _broker(monkeypatch: pytest.MonkeyPatch, response: dict) -> tuple[AlpacaBroker, list[dict]]:
    settings = SimpleNamespace(alpaca_api_key="key", alpaca_secret_key="secret")
    broker = AlpacaBroker(settings)
    captured: list[dict] = []

    def _request(method, path, **kwargs):
        captured.append(kwargs.get("json") or {})
        return response

    monkeypatch.setattr(broker, "_request", _request)
    return broker, captured


def test_stop_loss_is_sent_as_oto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpaca ignores a bare stop_loss; OTO is what registers the stop leg."""
    broker, captured = _broker(
        monkeypatch,
        {"id": "o1", "status": "filled", "filled_qty": "10", "filled_avg_price": "100.0"},
    )

    broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=10, stop_loss=95.0))

    assert captured[0]["order_class"] == "oto"
    # Compare numerically: the payload form ("95" vs "95.0") is not the contract.
    assert float(captured[0]["stop_loss"]["stop_price"]) == pytest.approx(95.0)


def test_fractional_equity_order_drops_the_oto_leg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: Alpaca answers 422 "invalid order_class" to an OTO fractional.

    At a small NAV every equity entry is fractional (JNJ 0.3277 @ 261.24 was
    the live case), so attaching the stop leg rejected the whole order.
    """
    broker, captured = _broker(
        monkeypatch,
        {"id": "o1", "status": "filled", "filled_qty": "0.3277", "filled_avg_price": "261.24"},
    )

    broker.place_order(Order(symbol="JNJ", side=Side.BUY, quantity=0.3277, stop_loss=250.0))

    assert "order_class" not in captured[0]
    assert "stop_loss" not in captured[0]
    assert captured[0]["qty"] == "0.3277"


def test_order_without_stop_stays_simple(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, captured = _broker(
        monkeypatch,
        {"id": "o1", "status": "filled", "filled_qty": "1", "filled_avg_price": "100.0"},
    )

    broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=1))

    assert "order_class" not in captured[0]
    assert "stop_loss" not in captured[0]


def test_accepted_order_is_not_a_partial_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, _ = _broker(
        monkeypatch,
        {"id": "o1", "status": "accepted", "filled_qty": "0", "filled_avg_price": None},
    )

    fill = broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=10, stop_loss=95.0))

    assert fill.status == OrderStatus.ACCEPTED
    assert fill.quantity == 0
    assert "awaiting fill" in (fill.reason or "")


def test_rejection_reason_is_surfaced(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, _ = _broker(
        monkeypatch,
        {
            "id": "o1",
            "status": "rejected",
            "filled_qty": "0",
            "reject_reason": "insufficient buying power",
        },
    )

    fill = broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=10))

    assert fill.status == OrderStatus.REJECTED
    assert fill.reason == "insufficient buying power"


def test_partial_fill_reports_quantities(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, _ = _broker(
        monkeypatch,
        {"id": "o1", "status": "partially_filled", "filled_qty": "4", "filled_avg_price": "100.5"},
    )

    fill = broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=10))

    assert fill.status == OrderStatus.PARTIAL
    assert fill.quantity == 4
    assert fill.fill_price == 100.5


def test_account_maps_last_equity_and_crypto_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Day P/L needs the prior close equity; crypto_status gates crypto orders."""
    broker, _ = _broker(
        monkeypatch,
        {
            "cash": "680.43",
            "equity": "889.73",
            "buying_power": "680.43",
            "last_equity": "889.73403738",
            "currency": "USD",
            "crypto_status": "ACTIVE",
        },
    )

    account = broker.get_account()

    assert account.equity == pytest.approx(889.73)
    assert account.last_equity == pytest.approx(889.73403738)
    assert account.crypto_status == "ACTIVE"


def test_get_orders_maps_alpaca_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, _ = _broker(
        monkeypatch,
        [
            {
                "id": "o1",
                "symbol": "AMD",
                "side": "sell",
                "qty": "0.25167",
                "filled_qty": "0",
                "type": "market",
                "time_in_force": "day",
                "status": "canceled",
                "filled_avg_price": None,
                "submitted_at": "2026-12-12T10:00:00Z",
                "filled_at": None,
            }
        ],
    )

    rows = broker.get_orders(status="all", limit=10)

    assert rows[0].symbol == "AMD"
    assert rows[0].quantity == pytest.approx(0.25167)
    assert rows[0].status == "canceled"
    assert rows[0].filled_avg_price is None


def test_crypto_order_uses_gtc_and_drops_oto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Crypto venues reject day orders and have no OTO stop leg."""
    broker, captured = _broker(
        monkeypatch,
        {"id": "o1", "status": "filled", "filled_qty": "0.001", "filled_avg_price": "47691.5"},
    )

    broker.place_order(
        Order(symbol="BTC/USD", side=Side.BUY, quantity=0.001, stop_loss=40000.0)
    )

    assert captured[0]["time_in_force"] == "gtc"
    assert "order_class" not in captured[0]
    assert "stop_loss" not in captured[0]
    assert captured[0]["qty"] == "0.001"


def test_limit_order_sends_its_price(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, captured = _broker(
        monkeypatch,
        {"id": "o1", "status": "new", "filled_qty": "0", "filled_avg_price": None},
    )

    broker.place_order(
        Order(symbol="KO", side=Side.BUY, quantity=5, order_type="limit", limit_price=94.5)
    )

    assert captured[0]["type"] == "limit"
    assert captured[0]["limit_price"] == "94.5"


def test_fractional_fill_is_not_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    """0.001 BTC filled must not be reported as a zero-quantity 'accepted'."""
    broker, _ = _broker(
        monkeypatch,
        {"id": "o1", "status": "filled", "filled_qty": "0.001", "filled_avg_price": "47691.5"},
    )

    fill = broker.place_order(Order(symbol="BTC/USD", side=Side.BUY, quantity=0.001))

    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == pytest.approx(0.001)


def test_cancel_order_maps_alpaca_status_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    """204 cancels, 404/422 mean nothing left to do, 5xx is a real failure."""
    broker, _ = _broker(monkeypatch, {})

    class _Response:
        def __init__(self, code: int) -> None:
            self.status_code = code
            self.text = ""

    class _Client:
        def __init__(self, code: int) -> None:
            self.code = code
            self.urls: list[str] = []

        def delete(self, url: str) -> _Response:
            self.urls.append(url)
            return _Response(self.code)

    client = _Client(204)
    monkeypatch.setattr(broker, "_get_client", lambda: client)

    assert broker.cancel_order("abc") is True
    assert client.urls[0].endswith("/v2/orders/abc")

    monkeypatch.setattr(broker, "_get_client", lambda: _Client(404))
    assert broker.cancel_order("gone") is False

    monkeypatch.setattr(broker, "_get_client", lambda: _Client(500))
    with pytest.raises(BrokerUnavailable):
        broker.cancel_order("boom")


def test_protective_stop_is_a_separate_stop_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Crypto rejects OTO legs, so the stop must be its own simple stop_limit."""
    broker, captured = _broker(monkeypatch, {"id": "s1", "status": "accepted"})

    row = broker.place_protective_stop("ETH/USD", 0.0369, 1390.35)

    payload = captured[0]
    assert payload["type"] == "stop_limit"
    assert payload["side"] == "sell"
    assert payload["time_in_force"] == "gtc"
    assert float(payload["stop_price"]) == pytest.approx(1390.35)
    # The limit rests below the trigger so a wick does not leave it unfilled.
    assert float(payload["limit_price"]) < 1390.35
    assert "order_class" not in payload
    assert row is not None and row.type == "stop_limit"


def test_equity_prices_are_rounded_to_whole_cents(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpaca refuses sub-penny prices, which silently left positions unprotected.

    An ATR-derived stop is a float with many decimals, and Alpaca answers it with
    422 "sub-penny increment does not fulfill minimum pricing criteria". The
    order is then never resting at the venue, so the position runs naked.
    """
    broker, captured = _broker(monkeypatch, {"id": "o1", "status": "accepted", "filled_qty": "0"})

    broker.place_order(
        Order(symbol="NVDA", side=Side.BUY, quantity=10, stop_loss=135.1230895, take_profit=444.6890815)
    )

    payload = captured[0]
    assert payload["stop_loss"]["stop_price"] == "135.12"
    assert payload["take_profit"]["limit_price"] == "444.69"


def test_crypto_prices_keep_their_precision(monkeypatch: pytest.MonkeyPatch) -> None:
    """Crypto quotes are sub-cent; rounding them to a cent would move the stop."""
    broker, captured = _broker(monkeypatch, {"id": "s1", "status": "accepted"})

    broker.place_protective_stop("ETH/USD", 0.0369, 1390.356789)

    assert float(captured[0]["stop_price"]) == pytest.approx(1390.356789)


def test_equity_protective_stop_lands_on_a_cent(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, captured = _broker(monkeypatch, {"id": "s1", "status": "accepted"})

    broker.place_protective_stop("KO", 10, 55.4321)
    broker.place_take_profit("KO", 10, 71.9876)

    stop, target = captured
    assert stop["stop_price"] == "55.43"
    assert stop["limit_price"] == "55.15"       # 55.43 * (1 - 0.005) = 55.1528...
    assert target["limit_price"] == "71.99"


def test_a_sell_never_asks_for_more_than_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rounding a balance must go down, not to nearest.

    0.151457336 rendered at 8 places rounds to 0.15145734, and Alpaca refuses
    the whole exit: "insufficient balance (requested 0.15145734, available
    0.151457336)".
    """
    broker, captured = _broker(monkeypatch, {"id": "o1", "status": "accepted", "filled_qty": "0"})

    broker.place_order(Order(symbol="ETH/USD", side=Side.SELL, quantity=0.151457336))

    sent = float(captured[0]["qty"])
    assert sent <= 0.151457336
    assert sent == pytest.approx(0.15145733)


def test_fractional_equity_stops_use_a_day_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpaca refuses fractional GTC stops, which is every fractional holding."""
    broker, captured = _broker(monkeypatch, {"id": "s1", "status": "accepted"})

    broker.place_protective_stop("AMD", 0.25167, 401.01)
    broker.place_protective_stop("KO", 10, 55.43)
    broker.place_protective_stop("ETH/USD", 0.0369, 1390.35)

    fractional, whole, crypto = captured
    assert fractional["time_in_force"] == "day"
    assert whole["time_in_force"] == "gtc"
    assert crypto["time_in_force"] == "gtc"


def test_place_order_refuses_stop_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop must never silently degrade into a market order."""
    broker, captured = _broker(monkeypatch, {})

    with pytest.raises(BrokerUnavailable):
        broker.place_order(
            Order(symbol="ETH/USD", side=Side.BUY, quantity=0.01, order_type="stop_limit")
        )

    assert captured == []


def test_pending_crypto_order_is_re_read_until_filled(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fill that lands a second late must not be booked as an unfilled order."""
    broker, _ = _broker(monkeypatch, {})
    reads = {"n": 0}

    def _request(method, path, **kwargs):
        if method == "GET":
            reads["n"] += 1
            return {
                "id": "o1",
                "status": "filled",
                "filled_qty": "0.0184",
                "filled_avg_price": "1464.77",
            }
        return {"id": "o1", "status": "pending_new", "filled_qty": "0"}

    monkeypatch.setattr(broker, "_request", _request)
    monkeypatch.setattr(alpaca_module.time, "sleep", lambda _s: None)

    fill = broker.place_order(Order(symbol="ETH/USD", side=Side.BUY, quantity=0.0184))

    assert reads["n"] == 1
    assert fill.status == OrderStatus.FILLED
    assert fill.quantity == pytest.approx(0.0184)
    assert fill.fill_price == pytest.approx(1464.77)


def test_accepted_equity_order_is_not_polled(monkeypatch: pytest.MonkeyPatch) -> None:
    """A DAY equity order outside hours is genuinely queued; re-reading it is noise."""
    broker, _ = _broker(monkeypatch, {})
    methods: list[str] = []

    def _request(method, path, **kwargs):
        methods.append(method)
        return {"id": "o1", "status": "accepted", "filled_qty": "0"}

    monkeypatch.setattr(broker, "_request", _request)

    fill = broker.place_order(Order(symbol="KO", side=Side.BUY, quantity=1))

    assert methods == ["POST"]
    assert fill.status == OrderStatus.ACCEPTED


def test_credentials_follow_the_venue_switch() -> None:
    """Alpaca keys are per-venue, so flipping the host has to flip the key pair.

    Sending a paper key to the live host (or the reverse) is a 401 on
    everything: the switch would break the venue it was just pointed at.
    """
    settings = Settings(
        alpaca_api_key="AKLIVE",
        alpaca_secret_key="livesecret",
        alpaca_paper_api_key="PKPAPER",
        alpaca_paper_secret_key="papersecret",
    )
    broker = AlpacaBroker(settings)

    assert broker._credentials() == ("PKPAPER", "papersecret")
    assert broker._get_client().headers["APCA-API-KEY-ID"] == "PKPAPER"

    broker.live_enabled = True

    assert broker._credentials() == ("AKLIVE", "livesecret")
    # The pooled client is rebuilt, so the header cannot keep the old venue's key.
    assert broker._get_client().headers["APCA-API-KEY-ID"] == "AKLIVE"

    broker.live_enabled = False

    assert broker._get_client().headers["APCA-API-KEY-ID"] == "PKPAPER"



