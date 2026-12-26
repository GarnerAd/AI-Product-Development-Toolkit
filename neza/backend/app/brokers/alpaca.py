"""Alpaca broker adapter (REST v2).

Routes to the paper API by default. When the runtime live-trading switch is
flipped, all requests route to Alpaca's live API instead. The switch lives in
the SystemFlag table (`live_trading_enabled`) and is exposed via the API.
"""
from __future__ import annotations

import math
import time

import httpx

from ..schemas.agent import CONTRACT_MULTIPLIER, Fill, Order, OrderStatus, is_option_symbol
from .base import Broker, BrokerAccount, BrokerOrder, BrokerPosition, BrokerUnavailable

_REJECTED_STATUSES = {"rejected", "canceled", "cancelled", "expired", "replaced", "suspended"}

# Orders that can still turn into a fill a moment later.
_PENDING_STATUSES = {"pending_new", "accepted", "new", "held"}

# How far under the trigger to rest a protective stop_limit sell.
STOP_LIMIT_OFFSET = 0.005


def _num(value, default: float = 0.0) -> float:
    """Coerce an Alpaca JSON scalar (often a string, sometimes null) to float."""
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _opt_num(value) -> float | None:
    """Like `_num` but preserves "absent" as None instead of inventing a zero."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None



def _qty_str(value: float) -> str:
    """Render a quantity without exponent notation, trailing zeros, or rounding up.

    `str(0.25167)` is fine but `str(1e-05)` is not, and Alpaca rejects
    exponent-form numbers in qty fields.

    The 8th decimal is *truncated*, not rounded: a crypto balance of
    0.151457336 formatted to 8 places rounds to 0.15145734, and Alpaca answers
    "insufficient balance (requested 0.15145734, available 0.151457336)" — the
    exit is refused over a rounding step. A sell may never ask for more than is
    held, so the surplus digit is dropped.
    """
    scaled = math.floor(float(value) * 1e8 + 1e-9)
    text = f"{scaled / 1e8:.8f}".rstrip("0").rstrip(".")
    return text or "0"


def _price_str(symbol: str, value: float) -> str:
    """Render an order price on the venue's tick.

    Equity orders have to sit on a whole cent. Alpaca answers anything finer
    with 422 "sub-penny increment does not fulfill minimum pricing criteria",
    which is exactly what every ATR-derived stop and target looked like — so the
    protective leg was refused and the position ran naked. Crypto quotes carry
    sub-cent precision, so those keep it.

    A price is not a balance, so this rounds to the tick rather than truncating.
    """
    if is_option_symbol(symbol):
        # A contract ticks in nickels above $3.00 and in pennies at or below it.
        # A mid like 5.13 sits off the nickel grid and is answered with 422
        # "invalid price increment" — meaning a perfectly good mid order never
        # reaches the book. Snap to the grid.
        step = 0.05 if float(value) > 3.0 else 0.01
        return f"{round(round(float(value) / step) * step, 2):.2f}"
    decimals = 8 if "/" in symbol else 2
    text = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def _tif_for(symbol: str, quantity: float) -> str:
    """Time-in-force the protective sell may use.

    Alpaca refuses a *fractional* equity order with `gtc` — "stop/stop_limit
    fractional GTC orders are not enabled" — which is every fractional share
    position the loop buys. A `day` stop is accepted, and although it expires at
    the close, the manager re-checks the book each cycle and re-arms what is
    missing; a stop that has to be renewed is worth incomparably more than no
    stop at all. Crypto quotes fractional by nature and keeps `gtc`.

    Options are `day` only: the venue does not carry a resting multi-day order
    on a contract, so the whole-number check must not hand one `gtc`.
    """
    if is_option_symbol(symbol):
        return "day"
    if "/" in symbol or float(quantity).is_integer():
        return "gtc"
    return "day"


class AlpacaBroker(Broker):
    name = "alpaca"

    def __init__(self, settings) -> None:
        self._settings = settings
        self._key = settings.alpaca_api_key.strip()
        self._secret = settings.alpaca_secret_key.strip()
        self._paper_base = "https://paper-api.alpaca.markets"
        self._live_base = "https://api.alpaca.markets"
        self._live_enabled = False  # runtime override; flipped via API
        self._client: httpx.Client | None = None

    @property
    def live_enabled(self) -> bool:
        return self._live_enabled

    @live_enabled.setter
    def live_enabled(self, value: bool) -> None:
        self._live_enabled = bool(value)
        # Recreate the HTTP client so it picks up the new base URL and key pair
        self._client = None

    @property
    def _base(self) -> str:
        return self._live_base if self._live_enabled else self._paper_base

    def _credentials(self) -> tuple[str, str]:
        """The key pair matching the host this broker is currently pointing at.

        Alpaca issues keys per venue, so flipping the switch also has to flip
        the credentials: a paper key on the live host is a 401, and a live key
        on the paper host is too. Settings resolves the pair; broker test
        doubles built from a bare namespace fall back to the default pair.
        """
        resolver = getattr(self._settings, "alpaca_keys", None)
        if resolver is None:
            return self._key, self._secret
        return resolver(self._live_enabled)

    def is_available(self) -> bool:
        key, secret = self._credentials()
        return bool(key and secret)

    def _get_client(self) -> httpx.Client:
        """Lazily create and reuse a pooled HTTP client (connection pooling / keep-alive)."""
        if self._client is None:
            key, secret = self._credentials()
            self._client = httpx.Client(
                headers={
                    "APCA-API-KEY-ID": key,
                    "APCA-API-SECRET-KEY": secret,
                },
                timeout=15.0,
            )
        return self._client

    def _request(self, method: str, path: str, **kwargs):
        resp = self._get_client().request(
            method,
            self._base + path,
            **kwargs,
        )
        if resp.status_code >= 400:
            raise BrokerUnavailable(f"Alpaca {method} {path} -> {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    def shutdown(self) -> None:
        """Close the pooled HTTP client."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def place_order(self, order: Order) -> Fill:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        is_crypto = "/" in order.symbol
        is_option = is_option_symbol(order.symbol)
        if order.order_type not in {"market", "limit"}:
            # Never let a stop or stop_limit degrade into a market order here.
            raise BrokerUnavailable(
                f"order_type {order.order_type!r} must be placed via place_protective_stop"
            )
        if is_option and not float(order.quantity).is_integer():
            # A contract cannot be split. Sending 1.5 would be a 422 that looks
            # like a venue problem rather than the sizing bug it is.
            raise BrokerUnavailable(f"option quantity {order.quantity:g} is not a whole number of contracts")
        tif = order.time_in_force or "day"
        if is_crypto and tif == "day":
            # Crypto venues have no session, so they reject day orders outright.
            tif = "gtc"
        if is_option:
            # And the reverse: a contract order lives for one session. `gtc`
            # here would be refused outright, not quietly shortened.
            tif = "day"
        payload: dict = {
            "symbol": order.symbol,
            "qty": _qty_str(order.quantity),
            "side": order.side.value,
            "type": order.order_type,
            "time_in_force": tif,
        }
        if payload["type"] == "limit":
            if order.limit_price is None:
                raise BrokerUnavailable("limit order requires a limit_price")
            payload["limit_price"] = _price_str(order.symbol, order.limit_price)
        # Alpaca refuses `order_class` on a fractional equity order — 422
        # "invalid order_class" — and at a small NAV almost every equity entry
        # is fractional, so attaching legs there rejects the whole order. Legs
        # are only attached when the venue will take them; a fractional entry
        # gets its stop from `_protect()` after the fill, exactly like crypto.
        # Options carry no bracket legs at all: the venue answers an option
        # order with an `order_class` by refusing it, and the position manager
        # owns the premium exit anyway.
        fractional_equity = not is_crypto and not float(order.quantity).is_integer()
        if (order.stop_loss or order.take_profit) and not is_crypto and not is_option and not fractional_equity:
            # Alpaca ignores a bare `stop_loss` on a simple order; the class is
            # what actually registers the protective legs. With both a stop and
            # a target the entry becomes a bracket (`otoco`), which links the
            # legs: when one fills, the other is cancelled at the venue — no
            # orphaned sell can survive the exit. With only a stop, `oto` is the
            # right (and cheaper) class.
            # Crypto does not support either, so a stop there is dropped rather
            # than silently producing a rejected order; `_protect()` places the
            # legs separately after the fill instead.
            if order.stop_loss and order.take_profit:
                payload["order_class"] = "otoco"
                payload["take_profit"] = {
                    "limit_price": _price_str(order.symbol, order.take_profit)
                }
            else:
                payload["order_class"] = "oto"
            if order.stop_loss:
                payload["stop_loss"] = {"stop_price": _price_str(order.symbol, order.stop_loss)}
        data = self._request("POST", "/v2/orders", json=payload)
        if is_crypto:
            # Crypto market orders frequently return `pending_new` with nothing
            # filled. Reporting that verbatim makes a filled trade look unfilled:
            # it gets dropped from the audit trail and never counted. Equities are
            # left alone — an accepted DAY order really is just queued.
            data = self._await_fill(data)

        raw_status = str(data.get("status") or "").lower()
        # Fractional fills must not be truncated to zero — that would turn a
        # filled crypto order into a phantom "accepted".
        filled_qty = _num(data.get("filled_qty"))
        avg_price = _num(data.get("filled_avg_price"))
        if is_option:
            # The venue quotes a contract per share; everything above this
            # adapter counts in dollars per contract. This is the inbound half
            # of the one conversion the platform allows.
            avg_price *= CONTRACT_MULTIPLIER

        # Derive status from quantities, not the label alone: an "accepted"
        # order has filled nothing yet and must never be treated as a partial
        # fill (that would cause the caller to resubmit and duplicate it).
        if raw_status in _REJECTED_STATUSES:
            status = OrderStatus.REJECTED
            reason = str(data.get("reject_reason") or raw_status)
        elif filled_qty >= order.quantity - 1e-9:
            status = OrderStatus.FILLED
            reason = None
        elif filled_qty > 0:
            status = OrderStatus.PARTIAL
            reason = f"partially filled {filled_qty:g}/{order.quantity:g}"
        else:
            status = OrderStatus.ACCEPTED
            reason = f"order {raw_status or 'accepted'}; awaiting fill"

        return Fill(
            order_id=data.get("id", order.order_id),
            symbol=order.symbol,
            side=order.side,
            quantity=filled_qty,
            fill_price=round(avg_price, 4),
            slippage_bps=0.0,
            status=status,
            reason=reason,
        )

    def get_positions(self) -> list[BrokerPosition]:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        out: list[BrokerPosition] = []
        for row in self._request("GET", "/v2/positions"):
            qty = _num(row.get("qty"))
            out.append(
                BrokerPosition(
                    symbol=str(row.get("symbol") or ""),
                    quantity=qty,
                    avg_entry_price=_num(row.get("avg_entry_price")),
                    market_value=_num(row.get("market_value")),
                    asset_class=row.get("asset_class"),
                )
            )
        return out


    def get_account(self) -> BrokerAccount:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        a = self._request("GET", "/v2/account")
        return BrokerAccount(
            cash=_num(a.get("cash")),
            equity=_num(a.get("equity")),
            buying_power=_num(a.get("buying_power")),
            last_equity=_opt_num(a.get("last_equity")),
            currency=str(a.get("currency") or "USD"),
            crypto_status=a.get("crypto_status"),
        )

    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        rows = self._request(
            "GET",
            "/v2/orders",
            params={"status": status, "limit": limit, "direction": "desc"},
        )
        if not isinstance(rows, list):
            return []
        return [
            BrokerOrder(
                id=str(row.get("id") or ""),
                symbol=str(row.get("symbol") or ""),
                side=str(row.get("side") or ""),
                quantity=_num(row.get("qty")),
                filled_quantity=_num(row.get("filled_qty")),
                type=str(row.get("type") or "market"),
                time_in_force=str(row.get("time_in_force") or "day"),
                status=str(row.get("status") or "unknown"),
                filled_avg_price=_opt_num(row.get("filled_avg_price")),
                submitted_at=row.get("submitted_at"),
                filled_at=row.get("filled_at"),
            )
            for row in rows
        ]


    def cancel_all_orders(self) -> int:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        data = self._request("DELETE", "/v2/orders")
        return len(data) if isinstance(data, list) else 0

    def _await_fill(self, data: dict, attempts: int = 5, delay: float = 1.0) -> dict:
        """Re-read a just-placed crypto order while it is still `pending_new`.

        Without this, a market order that fills a second later is booked as
        "accepted, qty 0" — dropped from the trade log and never counted against
        the daily cap, while the position exists at the broker.
        """
        raw_status = str(data.get("status") or "").lower()
        if raw_status not in _PENDING_STATUSES:
            return data
        order_id = data.get("id")
        if not order_id:
            return data

        for _ in range(attempts):
            time.sleep(delay)
            try:
                fresh = self._request("GET", f"/v2/orders/{order_id}")
            except BrokerUnavailable:
                return data
            if not isinstance(fresh, dict):
                return data
            data = fresh
            if _num(data.get("filled_qty")) > 0:
                return data
            if str(data.get("status") or "").lower() not in _PENDING_STATUSES:
                return data
        return data

    def cancel_order(self, order_id: str) -> bool:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        if not order_id:
            return False
        # Uses the client directly: DELETE /v2/orders/{id} answers 204 with an
        # empty body, which `_request` cannot parse as JSON.
        resp = self._get_client().delete(self._base + f"/v2/orders/{order_id}")
        if resp.status_code in (404, 422):
            # Unknown, or already filled/cancelled — nothing left to cancel.
            return False
        if resp.status_code >= 400:
            raise BrokerUnavailable(
                f"Alpaca cancel {order_id} -> {resp.status_code}: {resp.text[:200]}"
            )
        return True

    def place_protective_stop(
        self, symbol: str, quantity: float, stop_price: float
    ) -> BrokerOrder | None:
        """Rest a stop_limit sell under a long position.

        Alpaca's crypto venue supports market, limit and stop_limit only, with
        `order_class` left simple — no OTO/bracket legs — so the stop is its own
        order. The limit sits just below the trigger because a sell stop that
        triggers exactly at its limit can sit unfilled through a wick.
        """
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        if is_option_symbol(symbol):
            # A resting stop on a contract prices in premium per share, and the
            # units above are dollars per contract: sending one as-is would be a
            # stop 100× away from the bid. The manager owns the option exit, so
            # this is wired to fail loudly rather than to be quietly wrong.
            raise BrokerUnavailable(
                f"a resting protective stop is not placed on an option contract ({symbol}); "
                "the position manager owns the premium exit"
            )
        if quantity <= 0 or stop_price <= 0:
            return None

        limit_price = stop_price * (1.0 - STOP_LIMIT_OFFSET)
        payload = {
            "symbol": symbol,
            "qty": _qty_str(quantity),
            "side": "sell",
            "type": "stop_limit",
            "time_in_force": _tif_for(symbol, quantity),
            "stop_price": _price_str(symbol, stop_price),
            "limit_price": _price_str(symbol, limit_price),
        }
        data = self._request("POST", "/v2/orders", json=payload)
        return BrokerOrder(
            id=str(data.get("id") or ""),
            symbol=symbol,
            side="sell",
            quantity=quantity,
            filled_quantity=_num(data.get("filled_qty")),
            type="stop_limit",
            time_in_force="gtc",
            status=str(data.get("status") or "accepted"),
            filled_avg_price=_opt_num(data.get("filled_avg_price")),
            submitted_at=data.get("submitted_at"),
        )

    def place_take_profit(
        self, symbol: str, quantity: float, limit_price: float
    ) -> BrokerOrder | None:
        """Rest a plain limit sell at the profit target.

        A simple limit is the only profit-taking order the crypto venue accepts,
        and it is the right one: it fills at the target or better, and never
        worse, which is exactly what "bank the win" means.
        """
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        if is_option_symbol(symbol):
            raise BrokerUnavailable(
                f"a resting take-profit is not placed on an option contract ({symbol}); "
                "the position manager owns the premium exit"
            )
        if quantity <= 0 or limit_price <= 0:
            return None

        payload = {
            "symbol": symbol,
            "qty": _qty_str(quantity),
            "side": "sell",
            "type": "limit",
            "time_in_force": _tif_for(symbol, quantity),
            "limit_price": _price_str(symbol, limit_price),
        }
        data = self._request("POST", "/v2/orders", json=payload)
        return BrokerOrder(
            id=str(data.get("id") or ""),
            symbol=symbol,
            side="sell",
            quantity=quantity,
            filled_quantity=_num(data.get("filled_qty")),
            type="limit",
            time_in_force="gtc",
            status=str(data.get("status") or "accepted"),
            filled_avg_price=_opt_num(data.get("filled_avg_price")),
            submitted_at=data.get("submitted_at"),
        )

    def close_all_positions(self) -> int:
        if not self.is_available():
            raise BrokerUnavailable("Alpaca API keys are not configured")
        data = self._request("DELETE", "/v2/positions")
        return len(data) if isinstance(data, list) else 0