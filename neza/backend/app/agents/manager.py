"""PositionManagerAgent — runs the trades that are already open.

The loop used to be purely an entry machine: it analysed, sized, bought, and
then never looked at the position again. The only thing that could ever close a
trade was the resting stop, so every winner had exactly one way to end — giving
it all back — and the 30-day time stop printed in the strategy's `exit_rule` did
not exist in any code path.

This agent closes that gap. Each cycle, for every open position:

* **+1R** → sell half and move the stop to breakeven. That is the moment a
  winning trade becomes a real one: the booked half pays for the losing trades
  the system will inevitably take, and the remainder can no longer hurt.
* **+2R** → trail the stop 1.5R behind the best print, so a trend keeps paying
  while the give-back stays bounded.
* **target / time stop** → close, whether or not the venue accepted a resting
  profit order.
* **strongly negative news** → close before the stop has to.
* **a position without a stop** (manual, legacy, or a failed placement) → adopt
  it and put one on.

Every sell is reduce-only: the quantity is clamped to what the broker says is
held, and a position that is already flat is never sold. Orders are cancelled
before a replacement is placed, so two legs can never quote different quantities
against the same position.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..brokers import BrokerUnavailable, get_broker
from ..schemas.agent import AgentRole, ExitAction, Order, Side
from ..services import exit_plan
from ..services.market_data.bars import bar_symbol
from ..services.protection import bare_symbol, clear_exit_orders
from .base import BaseAgent

logger = logging.getLogger(__name__)

# News this bad closes a position regardless of where the stop sits: the point
# of the stop is to bound the loss, and a name with a fraud investigation in it
# can gap straight through one.
NEWS_EXIT = -0.5
# How far past the stop the price has to be before the manager force-closes.
# A stop order that has just triggered is still working at the venue; racing it
# with a market sell would sell the position twice.
STOP_BREACH_BUFFER = 0.005


class PositionManagerAgent(BaseAgent):
    role = AgentRole.MANAGER

    def __init__(self, broker=None) -> None:
        super().__init__("PositionManagerAgent")
        self.broker = broker or get_broker()

    # --- public ---------------------------------------------------------
    def manage(
        self,
        prices: dict[str, float] | None = None,
        news_scores: dict[str, float] | None = None,
        now: datetime | None = None,
    ) -> list[ExitAction]:
        """Review every open position. Never raises: the loop must keep running."""
        prices = prices or {}
        news_scores = news_scores or {}
        now = now or datetime.now(timezone.utc)

        try:
            positions = self.broker.get_positions()
        except BrokerUnavailable as exc:
            logger.warning("position manager: broker unavailable (%s); no review", exc)
            return []
        except Exception:  # noqa: BLE001 — a broker quirk must not stop the loop
            logger.warning("position manager: positions unreadable", exc_info=True)
            return []

        actions: list[ExitAction] = []
        for position in positions:
            if abs(position.quantity) < 1e-9:
                continue
            symbol = bar_symbol(position.symbol, position.asset_class)
            price = prices.get(symbol)
            if not price or price <= 0:
                price = self._mark(symbol, position)
            if not price or price <= 0:
                continue
            try:
                actions.extend(self._review(position, symbol, price, news_scores, now))
            except Exception:  # noqa: BLE001 — one bad position must not stop the rest
                logger.warning("position manager: review of %s failed", symbol, exc_info=True)
        return actions

    # --- one position ---------------------------------------------------
    def _review(self, position, symbol: str, price: float, news_scores: dict, now: datetime) -> list[ExitAction]:
        plan = exit_plan.load(symbol)
        if plan is None:
            # A holding we did not open (manual ticket, legacy trade, or a fill
            # whose plan could not be written). Give it the same contract every
            # other position has rather than leaving it unmanaged.
            return self._adopt(position, symbol, price)

        held = abs(position.quantity)
        actions: list[ExitAction] = []

        peak = plan.new_peak(price)
        if peak != plan.peak:
            plan.peak = round(peak, 4)
        r = plan.r_multiple(price)

        # A stop that should have fired and did not is a broken promise; honour
        # it here rather than waiting for a resting order that may not exist.
        breached = (
            price <= plan.stop * (1.0 - STOP_BREACH_BUFFER)
            if plan.direction > 0
            else price >= plan.stop * (1.0 + STOP_BREACH_BUFFER)
        )
        if breached:
            actions.append(self._close(symbol, held, price, "stop_out", plan, f"price {price:g} below stop {plan.stop:g}"))

        elif news_scores.get(symbol, 0.0) <= NEWS_EXIT:
            actions.append(
                self._close(symbol, held, price, "news_exit", plan, f"news score {news_scores[symbol]:+.2f}")
            )

        elif plan.target_hit(price):
            actions.append(self._close(symbol, held, price, "target", plan, f"target {plan.target:g} reached"))

        elif plan.time_stop_hit(now):
            actions.append(
                self._close(symbol, held, price, "time_stop", plan, f"held {plan.age_days(now):.1f}d > {plan.max_hold_days}d")
            )

        else:
            actions.extend(self._manage_winner(symbol, plan, held, price, r))
            actions.extend(self._ensure_legs(symbol, plan, price))
            exit_plan.save(plan)

        return actions

    def _ensure_legs(self, symbol: str, plan: exit_plan.ExitPlan, price: float) -> list[ExitAction]:
        """Re-arm protection the venue does not actually have.

        The plan is a record of intent. A placement can still have failed after
        it was written — a rejected price, a broker outage, a manual cancel — and
        then the position is naked while every record claims it is managed. That
        is exactly how three positions sat with no resting order at all: the
        manager only re-armed when R moved, so a missing stop was never noticed.
        Check the book, not the intention.

        Existence is not enough either. A stop for 0.15 units against a position
        that has since grown to 0.17 leaves the last 0.02 naked, and for the
        wrong reason: adding to a winner is exactly when the loop buys more. The
        leg has to *cover* what is held, so short coverage is re-armed just like
        a missing one.

        The quantity is read from the broker here rather than passed in: this
        runs after the winner's path, which may have just banked half the
        position, and re-arming for the pre-partial size would quote a stop for
        twice what is held.
        """
        held = self._held(symbol)
        if held is None or held <= 1e-9:
            # Unknown book, or already flat: neither is a position to protect.
            return []
        covered = self._stop_coverage(symbol)
        if covered is None:
            # Unreadable book: absence of evidence is not evidence of a hole, and
            # replacing a stop we cannot see would risk quoting two of them.
            return []
        # Truncating a quantity to the venue's precision leaves a few billionths
        # short on every crypto position. A hundredth of a percent is well above
        # that noise and far below any real shortfall, so this cannot thrash.
        tolerance = max(1e-8, held * 1e-4)
        if held - covered <= tolerance:
            return []

        self._arm(symbol, plan, held, price)
        after = self._stop_coverage(symbol)
        if not after or after + tolerance < held:
            # The re-arm did not stick; `_arm` already logged why.
            return []
        note = (
            f"no stop at the venue; re-armed at {plan.stop:g}"
            if covered <= tolerance
            else f"stop covered only {covered:g} of {held:g}; re-armed for {held:g} at {plan.stop:g}"
        )
        exit_plan.record(plan, note)
        return [
            ExitAction(
                symbol=symbol,
                action="protect",
                price=round(price, 4),
                stop=plan.stop,
                r_multiple=round(plan.r_multiple(price), 2),
                reason=note,
            )
        ]

    # --- the winner's path ----------------------------------------------
    def _manage_winner(self, symbol: str, plan: exit_plan.ExitPlan, held: float, price: float, r: float) -> list[ExitAction]:
        """Bank half at +1R, then ratchet the stop behind the move."""
        actions: list[ExitAction] = []

        if r >= exit_plan.PARTIAL_AT_R and not plan.partial_done:
            quantity = plan.partial_quantity(held)
            if quantity > 0:
                action = self._sell(
                    symbol, quantity, price, "partial", plan, f"{r:.2f}R — banking half"
                )
                actions.append(action)
                if action.quantity > 0:
                    plan.partial_done = True
                    remainder = max(held - action.quantity, 0.0)
                    # The stop moves to breakeven on the remainder, which is the
                    # whole point of taking the half off: the trade can no longer
                    # turn into a loss.
                    plan.stop = round(plan.stop_for(price), 4)
                    self._arm(symbol, plan, remainder, price)
                    exit_plan.record(plan, f"partial {action.quantity:g} at {r:.2f}R; stop → {plan.stop:g}")
                    exit_plan.save(plan)
                return actions

        desired = plan.stop_for(price)
        better = desired > plan.stop if plan.direction > 0 else desired < plan.stop
        if better:
            plan.stop = round(desired, 4)
            self._arm(symbol, plan, held, price)
            label = "trail" if r >= 2.0 else "breakeven"
            actions.append(
                ExitAction(
                    symbol=symbol,
                    action=label,
                    price=round(price, 4),
                    stop=plan.stop,
                    r_multiple=round(r, 2),
                    reason=f"{r:.2f}R — stop ratcheted to {plan.stop:g}",
                )
            )
            exit_plan.record(plan, f"{label} to {plan.stop:g} at {r:.2f}R")
        return actions

    # --- adopting an unmanaged holding ----------------------------------
    def _adopt(self, position, symbol: str, price: float) -> list[ExitAction]:
        """Put a stop on something the platform is holding but not managing."""
        entry = position.avg_entry_price or price
        atr = exit_plan.daily_move(symbol, entry)
        risk = exit_plan.STOP_ATR_MULT * atr
        side = "buy" if position.quantity > 0 else "sell"
        direction = 1 if side == "buy" else -1
        plan = exit_plan.ExitPlan(
            symbol=symbol,
            side=side,
            entry=round(entry, 4),
            stop=round(entry - direction * risk, 4),
            target=round(entry + direction * exit_plan.TARGET_R_MULT * risk, 4),
            atr=round(atr, 6),
            risk_per_unit=round(risk, 6),
            quantity=abs(position.quantity),
            opened_at=datetime.now(timezone.utc).isoformat(),
            # The age is unknown, so no time stop: closing a position of unknown
            # age on a clock the manager did not start would be arbitrary.
            max_hold_days=0,
            peak=round(price, 4),
        )
        exit_plan.record(plan, f"adopted at {price:g}; stop {plan.stop:g}")
        exit_plan.save(plan)
        self._arm(symbol, plan, abs(position.quantity), price)
        return [
            ExitAction(
                symbol=symbol,
                action="protect",
                price=round(price, 4),
                stop=plan.stop,
                r_multiple=round(plan.r_multiple(price), 2),
                reason=f"adopted unmanaged position; stop {plan.stop:g}, target {plan.target:g}",
            )
        ]

    # --- closing --------------------------------------------------------
    def _close(self, symbol: str, held: float, price: float, label: str, plan: exit_plan.ExitPlan, note: str) -> ExitAction:
        action = self._sell(symbol, held, price, label, plan, note)
        remaining = self._held(symbol)
        if remaining is None:
            # Unknown book: keep the plan so the next cycle re-checks rather
            # than losing track of a position that may still exist.
            return action
        if remaining <= 1e-9:
            exit_plan.clear(symbol)
        else:
            # The close only partially filled; protect what is left.
            self._arm(symbol, plan, remaining, price)
            exit_plan.save(plan)
        return action

    def _sell(self, symbol: str, quantity: float, price: float, label: str, plan: exit_plan.ExitPlan, note: str) -> ExitAction:
        """Reduce-only market sell. The quantity can never exceed what is held."""
        held = self._held(symbol)
        if held is None:
            return ExitAction(symbol=symbol, action=label, price=price, reason="broker unreadable — exit NOT sent")
        quantity = min(quantity, held)
        if quantity <= 0:
            return ExitAction(symbol=symbol, action=label, price=price, reason="nothing held — exit NOT sent")

        # Cancel the legs first: they quote the pre-exit quantity and would
        # oversell the account if one fired after this order.
        clear_exit_orders(self.broker, symbol)

        try:
            fill = self.broker.place_order(
                Order(
                    symbol=symbol,
                    side=Side.SELL,
                    quantity=quantity,
                    time_in_force="gtc" if "/" in symbol else "day",
                    reference_price=price,
                )
            )
        except BrokerUnavailable as exc:
            return ExitAction(symbol=symbol, action=label, price=price, reason=f"exit FAILED: {exc}")
        except Exception as exc:  # noqa: BLE001
            return ExitAction(symbol=symbol, action=label, price=price, reason=f"exit FAILED: {type(exc).__name__}")

        sold = float(getattr(fill, "quantity", 0.0) or 0.0)
        if sold <= 0:
            return ExitAction(
                symbol=symbol,
                action=label,
                price=price,
                reason=f"exit not filled ({getattr(fill, 'reason', '') or 'unknown'})",
            )

        filled_price = float(getattr(fill, "fill_price", 0.0) or price)
        self._book(symbol, sold, filled_price, f"exit:{label}", plan)
        return ExitAction(
            symbol=symbol,
            action=label,
            quantity=sold,
            price=round(filled_price, 4),
            stop=plan.stop,
            r_multiple=round(plan.r_multiple(filled_price), 2),
            reason=note,
        )

    # --- helpers --------------------------------------------------------
    def _arm(self, symbol: str, plan: exit_plan.ExitPlan, quantity: float, price: float) -> None:
        """(Re)place the stop and profit legs for `quantity` at the plan's levels."""
        if quantity <= 0:
            return
        clear_exit_orders(self.broker, symbol)
        # If a stop survived the sweep, placing another would sell the position
        # twice. Better an untrailed stop than a doubled one.
        if self._has_stop(symbol):
            logger.warning("position manager: stop for %s survived cancellation; not re-arming", symbol)
            return
        try:
            self.broker.place_protective_stop(symbol, quantity, plan.stop)
        except Exception:  # noqa: BLE001 — reported by the caller's action note
            logger.warning("position manager: could not arm stop for %s", symbol, exc_info=True)
            return
        place = getattr(self.broker, "place_take_profit", None)
        if place is None or plan.direction <= 0:
            return
        try:
            place(symbol, quantity, plan.target)
        except Exception:  # noqa: BLE001 — a missing target is not a safety failure
            # Expected on Alpaca: the stop already reserves the whole quantity
            # ("insufficient qty available ... held_for_orders"), so a second
            # sell leg cannot be rested against the same shares. The target is
            # still enforced — this agent closes at it in-loop — so this is
            # information, not a fault, and must not be a warning every cycle.
            logger.info(
                "position manager: no resting target for %s (the stop holds the shares; "
                "the target is enforced in-loop)",
                symbol,
            )

    def _stop_coverage(self, symbol: str) -> float | None:
        """Quantity of resting sell stops for `symbol`; None if the book is unreadable.

        Summed rather than capped at one: two stops of half the position protect
        it as well as one stop of all of it, and what matters here is coverage.
        """
        try:
            orders = self.broker.get_orders(status="open", limit=200)
        except Exception:  # noqa: BLE001 — an unknown book is not a known hole
            return None
        bare = bare_symbol(symbol)
        return sum(
            float(getattr(order, "quantity", 0.0) or 0.0)
            for order in orders
            if bare_symbol(order.symbol) == bare
            and order.type in {"stop", "stop_limit"}
            and order.side == "sell"
        )

    def _has_stop(self, symbol: str) -> bool:
        covered = self._stop_coverage(symbol)
        # An unreadable book is treated as protected: placing another stop on a
        # position whose orders we cannot see could quote two of them.
        return True if covered is None else covered > 0

    def _held(self, symbol: str) -> float | None:
        """Held quantity, or None when the broker could not be asked."""
        try:
            positions = self.broker.get_positions()
        except Exception:  # noqa: BLE001
            return None
        bare = bare_symbol(symbol)
        for position in positions:
            if bare_symbol(position.symbol) == bare:
                return abs(position.quantity)
        return 0.0

    @staticmethod
    def _mark(symbol: str, position) -> float | None:
        """Last resort price when the quote cache misses the symbol."""
        quantity = abs(position.quantity)
        if quantity > 0 and position.market_value:
            return abs(position.market_value) / quantity
        try:
            from ..services import universe

            return float(universe.close_series(symbol).iloc[-1])
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _book(symbol: str, quantity: float, price: float, strategy: str, plan: exit_plan.ExitPlan) -> None:
        """Record the exit in the trade log so realised P/L is not invisible."""
        try:
            import json

            from ..db import get_session
            from ..db.models import Trade

            session = get_session()
            try:
                session.add(
                    Trade(
                        run_id=strategy,
                        ts=datetime.now(timezone.utc),
                        symbol=symbol,
                        side=Side.SELL.value,
                        strategy=strategy,
                        quantity=quantity,
                        price=price,
                        stop_loss=plan.stop,
                        decision_json=json.dumps(
                            {
                                "entry": plan.entry,
                                "stop": plan.stop,
                                "target": plan.target,
                                "r_multiple": round(plan.r_multiple(price), 3),
                            }
                        ),
                    )
                )
                session.commit()
            finally:
                session.close()
        except Exception:  # noqa: BLE001 — the audit trail must not block an exit
            logger.warning("could not book exit for %s", symbol, exc_info=True)


