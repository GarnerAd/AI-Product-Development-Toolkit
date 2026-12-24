"""Interactive Brokers adapter (global exchanges).

Requires a running TWS / IB Gateway and the optional `ib_insync` package
(`pip install ib_insync`). Without those the adapter reports unavailable and
raises `BrokerUnavailable` on use, exactly like an unkeyed Alpaca adapter.
"""
from __future__ import annotations

from ..schemas.agent import Fill, Order, OrderStatus, Side
from .base import Broker, BrokerAccount, BrokerOrder, BrokerPosition, BrokerUnavailable


class IbkrBroker(Broker):
    name = "ibkr"

    def __init__(self, settings) -> None:
        self.host = settings.ibkr_host
        self.port = settings.ibkr_port
        self.client_id = settings.ibkr_client_id
        self._ib = None

    def is_available(self) -> bool:
        try:
            self._connect()
            return self._ib is not None and self._ib.isConnected()
        except Exception:  # noqa: BLE001
            return False

    def _connect(self) -> None:
        if self._ib is not None and self._ib.isConnected():
            return
        try:
            from ib_insync import IB  # optional dependency
        except ImportError as exc:
            raise BrokerUnavailable("ib_insync is not installed") from exc
        ib = IB()
        ib.connect(self.host, self.port, clientId=self.client_id, timeout=4)
        self._ib = ib

    def place_order(self, order: Order) -> Fill:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        from ib_insync import MarketOrder, Stock

        contract = Stock(order.symbol, "SMART", "USD")
        action = "BUY" if order.side == Side.BUY else "SELL"
        trade = self._ib.placeOrder(contract, MarketOrder(action, order.quantity))
        self._ib.sleep(2)  # allow a brief fill cycle
        status = OrderStatus.FILLED if trade.orderStatus.filled else OrderStatus.PARTIAL
        return Fill(
            order_id=str(trade.order.orderId),
            symbol=order.symbol,
            side=order.side,
            quantity=int(trade.orderStatus.filled),
            fill_price=float(trade.orderStatus.avgFillPrice or 0.0),
            slippage_bps=0.0,
            status=status,
        )

    def get_positions(self) -> list[BrokerPosition]:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        out: list[BrokerPosition] = []
        for pos in self._ib.positions():
            qty = int(pos.position)
            if qty == 0:
                continue
            out.append(BrokerPosition(symbol=pos.contract.symbol, quantity=qty, avg_entry_price=float(pos.avgCost), market_value=float(pos.avgCost * qty)))
        return out

    def get_account(self) -> BrokerAccount:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        values = {v.tag: float(v.value) for v in self._ib.accountValues()}
        return BrokerAccount(
            cash=values.get("TotalCashValue", 0.0),
            equity=values.get("NetLiquidation", 0.0),
            buying_power=values.get("BuyingPower", 0.0),
        )

    def cancel_all_orders(self) -> int:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        count = 0
        for trade in self._ib.openTrades():
            self._ib.cancelOrder(trade.order)
            count += 1
        return count

    def cancel_order(self, order_id: str) -> bool:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        for trade in self._ib.trades():
            if str(getattr(trade.order, "orderId", "")) == str(order_id):
                self._ib.cancelOrder(trade.order)
                return True
        return False

    def place_protective_stop(
        self, symbol: str, quantity: float, stop_price: float
    ) -> BrokerOrder | None:
        """Place a native stop order.

        Untested against a live gateway — there is no TWS/IB Gateway in this
        environment — so a failure here surfaces as an unprotected position and
        the execution layer flattens rather than assuming the stop exists.
        """
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        if quantity <= 0 or stop_price <= 0:
            return None
        from ib_insync import StopOrder

        contract = self._ib.qualifyContracts(
            self._ib.Stock(symbol)
        )[0]
        trade = self._ib.placeOrder(
            contract, StopOrder("SELL", quantity, round(float(stop_price), 2))
        )
        return BrokerOrder(
            id=str(getattr(trade.order, "orderId", "")),
            symbol=symbol,
            side="sell",
            quantity=quantity,
            type="stop",
            time_in_force=str(getattr(trade.order, "tif", "gtc")).lower(),
            status=str(getattr(getattr(trade, "orderStatus", None), "status", "submitted")).lower(),
        )

    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        """Map ib_insync trades onto the shared order model.

        Field access is defensive: `orderStatus` is unset until the gateway
        reports back, and quantities arrive as Decimal.
        """
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")

        rows: list[BrokerOrder] = []
        for trade in self._ib.trades():
            order = trade.order
            contract = getattr(trade, "contract", None) or getattr(order, "contract", None)
            status_obj = getattr(trade, "orderStatus", None)
            avg_fill = getattr(status_obj, "avgFillPrice", None) if status_obj else None
            rows.append(
                BrokerOrder(
                    id=str(getattr(order, "orderId", "")),
                    symbol=str(getattr(contract, "symbol", "") or ""),
                    side=str(getattr(order, "action", "")).lower(),
                    quantity=float(getattr(order, "totalQuantity", 0) or 0),
                    filled_quantity=float(getattr(trade, "filled", 0) or 0),
                    type=str(getattr(order, "orderType", "market")).lower(),
                    time_in_force=str(getattr(order, "tif", "day")).lower(),
                    status=str(getattr(status_obj, "status", "") or "unknown").lower(),
                    filled_avg_price=float(avg_fill) if avg_fill else None,
                )
            )

        if status == "open":
            rows = [r for r in rows if r.status in {"presubmitted", "pendingsubmit", "submitted"}]
        elif status == "closed":
            rows = [r for r in rows if r.status not in {"presubmitted", "pendingsubmit", "submitted"}]

        def _sort_key(row: BrokerOrder) -> int:
            try:
                return int(row.id)
            except (TypeError, ValueError):
                return 0

        rows.sort(key=_sort_key, reverse=True)
        return rows[:limit]

    def close_all_positions(self) -> int:
        if not self.is_available():
            raise BrokerUnavailable("IBKR gateway is not connected")
        from ib_insync import MarketOrder

        count = 0
        for pos in self._ib.positions():
            if pos.position == 0:
                continue
            action = "SELL" if pos.position > 0 else "BUY"
            self._ib.placeOrder(pos.contract, MarketOrder(action, abs(pos.position)))
            count += 1
        return count