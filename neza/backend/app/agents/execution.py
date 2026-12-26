"""ExecutionAgent — routes approved decisions through a Broker.

Handles partial fills (retrying the remainder), applies slippage, and provides
position reconciliation against the broker. The phase-5 simulated fill is
replaced by a real `Broker` call (paper by default, Alpaca when keyed).
"""
from __future__ import annotations

import time

from ..brokers import BrokerUnavailable, get_broker
from ..schemas.agent import (
    CONTRACT_MULTIPLIER,
    AgentRole,
    Fill,
    Order,
    OrderStatus,
    RiskDecision,
    Side,
    is_option_symbol,
    new_id,
)
from ..services.alerts.notify import notify
from ..services.protection import tidy_after_close
from .base import BaseAgent

# Alpaca refuses an entry while a resting opposite-side order exists on the same
# symbol ("potential wash trade detected ... opposite side limit order
# exists"). The usual culprit is our own protective stop under an existing
# long, so a second incremental buy of a name we already hold can never fill
# until that stop is cleared and the entry is retried.
_WASH_TRADE_MARKERS = ("wash trade", "opposite side limit order")


def _is_wash_trade(reason: str | None) -> bool:
    text = (reason or "").lower()
    return any(marker in text for marker in _WASH_TRADE_MARKERS)


class ExecutionAgent(BaseAgent):
    role = AgentRole.EXECUTION

    def __init__(self, broker=None, max_retries: int = 3) -> None:
        super().__init__("ExecutionAgent")
        self.broker = broker or get_broker()
        self.max_retries = max_retries

    def execute(self, risk: RiskDecision, price: float | None = None) -> Fill:
        """Place the order, retrying only genuine partial fills."""
        if risk.instrument == "option":
            return self._execute_option(risk)
        order_id = new_id("ord")
        remaining = risk.quantity
        filled_qty = 0
        total_notional = 0.0
        last_slippage = 0.0
        last_status = OrderStatus.REJECTED
        last_reason: str | None = None
        wash_retry_used = False

        for _ in range(self.max_retries + 1):
            order = Order(
                order_id=order_id,
                symbol=risk.symbol,
                side=risk.side,
                quantity=remaining,
                stop_loss=risk.stop_loss,
                take_profit=risk.target,
                reference_price=price,
            )
            try:
                fill = self.broker.place_order(order)
            except BrokerUnavailable as exc:
                if not wash_retry_used and _is_wash_trade(str(exc)):
                    # Alpaca answers the wash-trade block with a 403 rather than
                    # a rejected fill, so the retry has to start here too.
                    wash_retry_used = True
                    last_reason = str(exc)
                    self._cancel_opposite(risk.symbol, risk.side)
                    continue
                if wash_retry_used:
                    # The opposite side was already cleared for this attempt:
                    # fall through to the protection pass instead of returning,
                    # so a position stripped of its stop is never left naked.
                    last_reason = str(exc)
                    break
                return Fill(
                    order_id=order_id,
                    symbol=risk.symbol,
                    side=risk.side,
                    quantity=filled_qty,
                    fill_price=round(total_notional / filled_qty, 4) if filled_qty else 0.0,
                    slippage_bps=last_slippage,
                    status=OrderStatus.REJECTED,
                    reason=str(exc),
                )

            filled_qty += fill.quantity
            total_notional += fill.quantity * fill.fill_price
            last_slippage = fill.slippage_bps
            last_status = fill.status
            last_reason = fill.reason
            remaining -= fill.quantity

            # A wash-trade rejection means our own resting order is in the way
            # (normally the protective stop under a position we already hold).
            # Clear the opposite side once and resubmit; `_protect()` re-arms the
            # stop on whatever is held after the retry settles.
            if fill.status == OrderStatus.REJECTED and not wash_retry_used and _is_wash_trade(fill.reason):
                wash_retry_used = True
                self._cancel_opposite(risk.symbol, risk.side)
                continue

            if fill.status == OrderStatus.FILLED or remaining <= 0:
                break
            # Retry only a partial fill that actually filled shares. An accepted
            # order is already live at the broker, so resubmitting it would
            # create duplicate orders.
            if fill.status == OrderStatus.PARTIAL and fill.quantity > 0:
                continue
            break  # rejected, accepted, or nothing fillable

        avg_price = round(total_notional / filled_qty, 4) if filled_qty else 0.0
        if filled_qty >= risk.quantity:
            status = OrderStatus.FILLED
        elif filled_qty > 0:
            status = OrderStatus.PARTIAL
        elif last_status == OrderStatus.ACCEPTED:
            status = OrderStatus.ACCEPTED
        else:
            status = OrderStatus.REJECTED
        fill = Fill(
            order_id=order_id,
            symbol=risk.symbol,
            side=risk.side,
            quantity=filled_qty,
            fill_price=avg_price,
            slippage_bps=last_slippage,
            status=status,
            reason=last_reason,
        )

        # A filled long is only really done once its stop is resting. Crypto has
        # no OTO leg and a fractional equity order is refused one by Alpaca
        # ("invalid order_class"), so both take their stop as a separate order;
        # only a whole-share equity entry carries the leg at the venue.
        # This also runs when the entry reports ACCEPTED with nothing filled:
        # the stop is keyed off the position, not off the fill report.
        # A contract never reaches here: `_execute_option` returns above, and
        # neither venue will rest a stop on an option — the position manager
        # owns every option exit, so there is nothing to arm and nothing to
        # flatten over.
        fractional_equity = "/" not in risk.symbol and not float(risk.quantity).is_integer()
        if risk.side == Side.BUY and ("/" in risk.symbol or fractional_equity):
            fill = self._protect(fill, risk.stop_loss, risk.target)

        # Selling out leaves the exit legs behind as orphan sell orders.
        if risk.side == Side.SELL and fill.quantity > 0:
            cleared = tidy_after_close(self.broker, fill.symbol)
            if cleared:
                note = f"cancelled {cleared} orphaned exit order(s) (stop/target)"
                fill = fill.model_copy(
                    update={"reason": f"{fill.reason}; {note}" if fill.reason else note}
                )
        return fill

    def _execute_option(self, risk: RiskDecision) -> Fill:
        """Send one long-premium limit order.

        Three things differ from a share order, and each is a rejection if got
        wrong: the venue prices a contract per share while every number here is
        dollars per contract (so the limit is the mid, and the ×100 only exists
        inside the broker); the order is a plain limit with no bracket legs,
        because the venue will not carry them for options and the position
        manager owns the exit; and the time in force is `day`, because an option
        order that outlives the session it was priced in has no market to fill
        in.

        There is no fill-chasing loop. A limit at the mid is either filled or
        resting, and resubmitting a resting order would double the position — a
        contract is not something to chase with a market order. The one retry
        is a wash-trade refusal, which means the order never reached the book
        at all: the opposite side is cleared and it is sent once more.
        """
        spec = risk.option
        order_id = new_id("ord")
        if spec is None:
            return self._option_rejected(order_id, risk, "option order carries no contract details")
        limit = round(float(spec.mid), 2)
        order = Order(
            order_id=order_id,
            symbol=risk.symbol,
            side=risk.side,
            quantity=risk.quantity,
            order_type="limit",
            limit_price=limit,
            time_in_force="day",
            reference_price=limit,
        )
        try:
            fill = self.broker.place_order(order)
        except BrokerUnavailable as exc:
            # A wash-trade refusal means our own resting sell on the same
            # contract is in the way (an exit the manager sent and the venue has
            # not filled yet). The order never reached the book, so clearing the
            # opposite side and resubmitting once cannot double the position.
            if not _is_wash_trade(str(exc)):
                return self._option_rejected(order_id, risk, str(exc))
            self._cancel_opposite(risk.symbol, risk.side)
            try:
                fill = self.broker.place_order(order)
            except BrokerUnavailable as retry_exc:
                return self._option_rejected(order_id, risk, str(retry_exc))
        if fill.status == OrderStatus.ACCEPTED:
            # Resting at the mid, nothing filled yet. The position exists only
            # once it fills; a second submission would double it.
            fill = fill.model_copy(
                update={
                    "reason": f"limit @ {limit:.2f} resting ({fill.reason})"
                    if fill.reason
                    else f"limit @ {limit:.2f} resting"
                }
            )
        return fill

    @staticmethod
    def _option_rejected(order_id: str, risk: RiskDecision, reason: str) -> Fill:
        """A contract order that never reached the book: nothing was filled."""
        return Fill(
            order_id=order_id,
            symbol=risk.symbol,
            side=risk.side,
            quantity=0,
            fill_price=0.0,
            slippage_bps=0.0,
            status=OrderStatus.REJECTED,
            reason=reason,
        )

    def _cancel_opposite(self, symbol: str, side: Side) -> None:
        """Cancel resting same-symbol orders on the opposite side of `side`.

        A leftover stop (sell) of a prior entry would otherwise make Alpaca's
        wash-trade check reject a new buy, leaving the bot unable to add to or
        trim a position it already holds.
        """
        try:
            orders = self.broker.get_orders(status="open")
        except BrokerUnavailable:
            return
        bare = symbol.replace("/", "").upper()
        for order in orders:
            if order.symbol.replace("/", "").upper() != bare:
                continue
            if order.side == side.value:
                continue
            try:
                self.broker.cancel_order(order.id)
            except BrokerUnavailable:
                continue

    def _protect(self, fill: Fill, stop_price: float | None, target_price: float | None = None) -> Fill:
        """Rest a protective stop (and a profit target) under a filled long.

        Crypto venues accept simple orders only, and Alpaca refuses OTO legs on
        a fractional equity order, so for those neither leg can ride along with
        the entry. Order matters: the stop goes in first because it is the
        promise. If it cannot be placed the position is flattened rather than
        left open without an exit — an unprotected position is the one outcome
        this platform promises never to leave behind. The target is placed after
        and its failure is only reported, because a missing target costs an
        opportunity while a missing stop costs the account; the position manager
        still closes at the target level when it sees the price there.
        """
        # A crypto market order often returns `pending_new` with nothing filled
        # yet, so the fill report says 0 while the position is about to exist.
        # Ask the broker what is actually held rather than trusting that number.
        held = self._held_quantity(fill.symbol)
        if held is None:
            # The broker could not be queried, so we do not know whether a
            # position exists. Say so loudly rather than guessing either way.
            reason = "could not verify held position with broker; protective stop NOT placed"
            notify("unprotected_position", f"{fill.symbol}: {reason}")
            return fill.model_copy(update={"reason": reason})
        quantity = held or fill.quantity
        if quantity <= 0:
            # Confirmed nothing is held (rejected, or still pending with no
            # position), so there is nothing to protect.
            return fill

        if not stop_price:
            return self._flatten(fill, quantity, "approved decision carried no stop price")

        last_error = "unknown error"
        for _ in range(2):
            try:
                stop = self.broker.place_protective_stop(fill.symbol, quantity, stop_price)
            except BrokerUnavailable as exc:
                last_error = str(exc)
            except Exception as exc:  # noqa: BLE001 — a broker quirk must not crash the loop
                last_error = str(exc)
            else:
                if stop is not None:
                    # Keep any existing reason: a rejected entry still has to say
                    # why it was refused, even when a held position is re-armed.
                    note = f"protected {quantity:g} by stop_limit @ {stop_price:.2f}"
                    note += self._place_target(fill.symbol, quantity, stop_price, target_price)
                    return fill.model_copy(
                        update={"reason": f"{fill.reason}; {note}" if fill.reason else note}
                    )
                last_error = "broker does not support protective stops"
        return self._flatten(fill, quantity, f"protective stop failed: {last_error}")

    def _place_target(self, symbol: str, quantity: float, stop_price: float, target_price: float | None) -> str:
        """Place the profit leg; returns the note appended to the fill reason."""
        if not target_price or target_price <= stop_price:
            return ""
        place = getattr(self.broker, "place_take_profit", None)
        if place is None:
            return "; take-profit NOT supported by this broker"
        try:
            target = place(symbol, quantity, target_price)
        except BrokerUnavailable as exc:
            return f"; take-profit NOT placed ({exc})"
        except Exception as exc:  # noqa: BLE001
            return f"; take-profit NOT placed ({type(exc).__name__}: {exc})"
        if target is None:
            return "; take-profit NOT placed"
        return f"; take-profit limit @ {target_price:.2f}"

    def _held_quantity(self, symbol: str) -> float | None:
        """What the broker actually holds, allowing for a just-submitted order.

        Returns ``None`` when the broker could not be asked, which is different
        from ``0.0`` (asked, and nothing is held). Callers must treat the two
        differently: an unknown position must not be read as an empty one.
        """
        bare = symbol.replace("/", "").upper()
        answered = False
        for attempt in range(5):
            try:
                positions = self.broker.get_positions()
            except BrokerUnavailable:
                positions = None
            if positions is not None:
                answered = True
                for position in positions:
                    if position.symbol.replace("/", "").upper() == bare and position.quantity > 0:
                        return position.quantity
            if attempt < 4:
                time.sleep(1.0)
        return 0.0 if answered else None

    def _flatten(self, fill: Fill, quantity: float, why: str) -> Fill:
        """Sell back what was just bought, because it has no stop."""
        # Never sell more than the broker says is held. A stale fill quantity
        # must not turn a flatten into an oversell (which would open a short).
        held = self._held_quantity(fill.symbol)
        if held is not None:
            quantity = min(quantity, held)
        if quantity <= 0:
            reason = f"{why}; nothing held to flatten"
            return fill.model_copy(update={"reason": reason})
        try:
            self.broker.place_order(
                Order(
                    symbol=fill.symbol,
                    side=Side.SELL,
                    quantity=quantity,
                    # A contract has no GTC: an option order that outlives the
                    # session has no market to fill in.
                    time_in_force="day" if is_option_symbol(fill.symbol) else "gtc",
                    # `fill_price` is dollars per contract for an OCC symbol and
                    # the venue prices a contract per share, so the flatten has
                    # to convert or the paper book would pay 100× the premium.
                    reference_price=(
                        fill.fill_price / CONTRACT_MULTIPLIER
                        if is_option_symbol(fill.symbol)
                        else fill.fill_price
                    ),
                )
            )
        except BrokerUnavailable as exc:
            reason = f"{why}; FLATTEN FAILED ({exc}) — position is OPEN and UNPROTECTED"
            notify("unprotected_position", f"{fill.symbol} {quantity:g}: {reason}")
            return fill.model_copy(update={"reason": reason})

        reason = f"{why}; position flattened"
        notify("unprotected_position", f"{fill.symbol} {quantity:g}: {reason}")
        return fill.model_copy(update={"reason": reason})

    def reconcile(self, expected: dict[str, int]) -> dict:
        """Diff the expected positions against the broker's actual positions."""
        return self.broker.reconcile(expected)