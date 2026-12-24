"""In-process paper broker (deterministic, default in PAPER mode).

Fills up to `max_fill_per_order` shares per call (partial fills), applies a
fixed slippage to a reference price, and tracks cash + positions in memory.
"""
from __future__ import annotations

import datetime as dt

from ..schemas.agent import Fill, Order, OrderStatus, Side, new_id
from .base import Broker, BrokerAccount, BrokerOrder, BrokerPosition

_SLIPPAGE_BPS = 3.0

# Statuses that can still be cancelled; anything else is already final.
_OPEN_STATUSES = {"accepted", "new", "partially_filled", "pending_new", "held"}


class PaperBroker(Broker):
    name = "paper"

    def __init__(self, initial_cash: float = 1_000_000.0, max_fill_per_order: int = 1000) -> None:
        self.cash = initial_cash
        self.max_fill = max_fill_per_order
        self._positions: dict[str, dict] = {}  # symbol -> {quantity, avg_price}
        self._orders: list[BrokerOrder] = []


    def is_available(self) -> bool:
        return True

    def _fill_price(self, order: Order) -> tuple[float, float]:
        ref = order.reference_price or 100.0
        if order.side == Side.BUY:
            return round(ref * (1.0 + _SLIPPAGE_BPS / 1e4), 2), _SLIPPAGE_BPS
        return round(ref * (1.0 - _SLIPPAGE_BPS / 1e4), 2), _SLIPPAGE_BPS

    def place_order(self, order: Order) -> Fill:
        if order.quantity <= 0:
            return Fill(order_id=order.order_id, symbol=order.symbol, side=order.side, quantity=0, fill_price=0.0, slippage_bps=0.0, status=OrderStatus.REJECTED)

        fill_qty = min(order.quantity, self.max_fill)
        price, slip = self._fill_price(order)
        pos = self._positions.setdefault(order.symbol, {"quantity": 0, "avg_price": 0.0})
        signed = fill_qty if order.side == Side.BUY else -fill_qty

        # Update average entry + cash.
        prev_qty = pos["quantity"]
        total_cost = pos["avg_price"] * prev_qty + price * fill_qty
        new_qty = prev_qty + signed
        if new_qty != 0:
            pos["avg_price"] = round(total_cost / abs(new_qty), 4)
        else:
            pos["avg_price"] = 0.0
        pos["quantity"] = new_qty
        self.cash -= price * fill_qty if order.side == Side.BUY else -price * fill_qty

        status = OrderStatus.FILLED if fill_qty >= order.quantity else OrderStatus.PARTIAL
        self._orders.append(
            BrokerOrder(
                id=order.order_id,
                symbol=order.symbol,
                side=order.side.value,
                quantity=float(order.quantity),
                filled_quantity=float(fill_qty),
                type=order.order_type,
                time_in_force=order.time_in_force,
                status=status.value.lower(),
                filled_avg_price=price,
                submitted_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                filled_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            )
        )
        return Fill(order_id=order.order_id, symbol=order.symbol, side=order.side, quantity=fill_qty, fill_price=price, slippage_bps=slip, status=status)


    def get_positions(self) -> list[BrokerPosition]:
        out = []
        for symbol, pos in self._positions.items():
            if pos["quantity"] == 0:
                continue
            market_value = pos["quantity"] * pos["avg_price"]
            out.append(BrokerPosition(symbol=symbol, quantity=pos["quantity"], avg_entry_price=pos["avg_price"], market_value=round(market_value, 2)))
        return out

    def get_account(self) -> BrokerAccount:
        market_value = sum(p["quantity"] * p["avg_price"] for p in self._positions.values())
        equity = self.cash + market_value
        return BrokerAccount(
            cash=round(self.cash, 2),
            equity=round(equity, 2),
            buying_power=round(self.cash * 2.0 + market_value, 2),
        )

    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        orders = list(reversed(self._orders))
        if status == "open":
            orders = [o for o in orders if o.status in {"accepted", "new", "partially_filled"}]
        elif status == "closed":
            orders = [o for o in orders if o.status not in {"accepted", "new", "partially_filled"}]
        return orders[:limit]

    def cancel_all_orders(self) -> int:
        return 0  # no resting orders in the paper book

    def cancel_order(self, order_id: str) -> bool:
        for row in self._orders:
            if row.id != order_id:
                continue
            if row.status in _OPEN_STATUSES:
                row.status = "canceled"
                return True
            return False
        return False

    def place_protective_stop(
        self, symbol: str, quantity: float, stop_price: float
    ) -> BrokerOrder | None:
        """Record a resting stop so the paper book mirrors a real one."""
        if quantity <= 0 or stop_price <= 0:
            return None
        row = BrokerOrder(
            id=new_id("stop"),
            symbol=symbol,
            side="sell",
            quantity=float(quantity),
            type="stop_limit",
            time_in_force="gtc",
            status="accepted",
            submitted_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        )
        self._orders.append(row)
        return row

    def place_take_profit(
        self, symbol: str, quantity: float, limit_price: float
    ) -> BrokerOrder | None:
        """Record a resting profit-taking limit so the paper book mirrors a real one."""
        if quantity <= 0 or limit_price <= 0:
            return None
        row = BrokerOrder(
            id=new_id("tp"),
            symbol=symbol,
            side="sell",
            quantity=float(quantity),
            type="limit",
            time_in_force="gtc",
            status="accepted",
            submitted_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        )
        self._orders.append(row)
        return row

    def close_all_positions(self) -> int:
        count = 0
        for symbol in list(self._positions):
            qty = self._positions[symbol]["quantity"]
            if qty == 0:
                continue
            price = self._positions[symbol]["avg_price"]
            self.cash += qty * price
            self._positions[symbol] = {"quantity": 0, "avg_price": 0.0}
            count += 1
        return count