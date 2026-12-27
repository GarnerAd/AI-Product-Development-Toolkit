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

An option position is the one contract the venue will not take a resting leg
for, so it is managed entirely in-loop: the plan is written in dollars per
contract (entry = the debit, 1R = half of it), the exits are the same stop and
target, and the clock is the contract's own expiry rather than a day count —
Alpaca exercises anything that finishes a cent in the money, so a contract still
open on its last day is a share position nobody chose. The winner's path is the
same ladder: at +1R (a 50% premium gain) half the contracts are banked and the
rest moves to a breakeven stop, because a premium that has paid can go back to
zero while the market is shut.

Every sell is reduce-only: the quantity is clamped to what the broker says is
held, and a position that is already flat is never sold. Orders are cancelled
before a replacement is placed, so two legs can never quote different quantities
against the same position.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..brokers import BrokerUnavailable, get_broker
from ..schemas.agent import (
    CONTRACT_MULTIPLIER,
    AgentRole,
    ExitAction,
    Order,
    OCC_RE,
    Side,
    is_option_symbol,
)
from ..services import exit_plan
from ..services.market_data.bars import bar_symbol
from ..services.protection import (
    DUST_QTY,
    bare_symbol,
    clear_exit_orders,
    working_close_coverage,
)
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
# How many empty book reads in a row it takes to call a plan an orphan. One is
# not enough: the venue's position list drops a holding for a cycle now and
# then — a dust sliver vanishing between two polls, a fill that has not settled
# — and a plan thrown away is re-derived by the next adoption from the average
# entry and *that day's* ATR.
PRUNE_EMPTY_READS = 3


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
            if abs(position.quantity) <= DUST_QTY:
                continue
            is_option = is_option_symbol(position.symbol)
            # An OCC symbol is already its own market-data key: it has no quote
            # cache entry and no bar feed, so the only price for it is the
            # broker's own mark.
            symbol = position.symbol if is_option else bar_symbol(position.symbol, position.asset_class)
            price = None if is_option else prices.get(symbol)
            if not price or price <= 0:
                price = self._mark_option(position) if is_option else self._mark(symbol, position)
            if not price or price <= 0:
                continue
            if self._closing(symbol):
                # An exit is already working at the venue — the operator's close,
                # resting until the open. Alpaca holds every share a resting sell
                # covers, so arming a stop against it is answered 403
                # "insufficient qty available for order" every single cycle, and
                # sending a second exit would sell the position twice if both
                # filled. Four positions sat in that state for an hour and a half
                # after being closed pre-open. If the working order lapses
                # unfilled, the next cycle finds nothing here and re-arms.
                logger.debug("leaving %s alone: a close is already working at the venue", symbol)
                continue
            try:
                if is_option:
                    actions.extend(self._review_option(position, symbol, price, news_scores, now))
                else:
                    actions.extend(self._review(position, symbol, price, news_scores, now))
            except Exception:  # noqa: BLE001 — one bad position must not stop the rest
                logger.warning("position manager: review of %s failed", symbol, exc_info=True)
        # The book is the authority on what is held, so it is also the authority
        # on which plans are still live. Only a close this agent performs itself
        # clears a plan; a position that ended at the venue's own stop, or in a
        # flatten, left its flag behind for good.
        self._prune_orphan_plans(positions)
        return actions

    def _prune_orphan_plans(self, positions) -> None:
        """Forget plans for symbols the book no longer holds.

        Four of them had piled up (ETH/USD, JNJ, NVDA, XOM), so
        `/api/portfolio/exit-plans` listed ten plans for six positions and the
        dashboard drew stop and target levels for symbols nothing was holding.

        One empty read is not the book's last word, though. A plan thrown away
        is re-derived by the next adoption — from the average entry and *that
        day's* ATR — so a single missed read silently rewrites a live contract:
        DOGE/USD was opened on 2026-12-19 with a 0.0629 target, adopted again at
        18:47 on the 24th with 0.0601, and again at 22:08 on the 25th with
        0.0596, the same position on its third contract with nothing in the
        record to say it had ever been anything else. The miss is therefore
        counted on the plan (`missed_reads`) and only `PRUNE_EMPTY_READS` in a
        row is treated as a position that is really gone; any read that finds
        the symbol resets the count.
        """
        held = {
            exit_plan.bare(position.symbol)
            for position in positions
            if abs(getattr(position, "quantity", 0.0) or 0.0) > DUST_QTY
        }
        for row in exit_plan.list_plans():
            symbol = row.get("symbol")
            if not symbol:
                continue
            plan = exit_plan.ExitPlan(**row)
            if exit_plan.bare(symbol) in held:
                if plan.missed_reads:
                    # Back in the book: the run of empty reads is broken, so the
                    # next miss starts counting from one again.
                    plan.missed_reads = 0
                    exit_plan.save(plan)
                continue
            plan.missed_reads += 1
            if plan.missed_reads < PRUNE_EMPTY_READS:
                exit_plan.save(plan)
                logger.info(
                    "exit plan kept for %s: the book read missed it (%d of %d)",
                    symbol, plan.missed_reads, PRUNE_EMPTY_READS,
                )
                continue
            exit_plan.clear(symbol)
            logger.info(
                "exit plan dropped — nothing held in %s after %d empty reads",
                symbol, plan.missed_reads,
            )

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
        if held is None or held <= DUST_QTY:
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

    # --- one option position --------------------------------------------
    def _review_option(self, position, symbol: str, price: float, news_scores: dict, now: datetime) -> list[ExitAction]:
        """Review a long contract. `price` and the plan are dollars per contract.

        The same plan shape as a share position, read in the option's units:
        entry = the debit, stop = half of it, target = a double, and at +1R the
        bank that takes the profit off the table. What is absent is everything
        that assumes a resting leg — there is nowhere to rest one — so every
        exit here is an order this agent sends on the cycle it sees the premium,
        and the position is therefore never left with an exit the venue silently
        dropped.
        """
        plan = exit_plan.load(symbol)
        if plan is None:
            plan = self._adopt_option(position, symbol, price)
            if plan is None:
                return []
            return [
                ExitAction(
                    symbol=symbol,
                    action="protect",
                    price=round(price, 4),
                    stop=plan.stop,
                    r_multiple=round(plan.r_multiple(price), 2),
                    reason=f"adopted unmanaged contract; stop {plan.stop:g}, target {plan.target:g}",
                )
            ]

        held = abs(position.quantity)
        peak = plan.new_peak(price)
        if peak != plan.peak:
            plan.peak = round(peak, 4)

        # A long option's stop is not a resting order, so a breach is only ever
        # acted on here — which makes the share path's "has it traded past the
        # stop" buffer meaningless: there is no venue leg to race.
        if price <= plan.stop:
            return [self._close(symbol, held, price, "stop_out", plan, f"premium {price:g} below stop {plan.stop:g}")]
        if news_scores.get(symbol, 0.0) <= NEWS_EXIT:
            return [self._close(symbol, held, price, "news_exit", plan, f"news score {news_scores[symbol]:+.2f}")]
        if plan.target_hit(price):
            return [self._close(symbol, held, price, "target", plan, f"target {plan.target:g} reached")]
        days_left = self._days_to_expiry(symbol, plan, now)
        if days_left is not None and days_left <= exit_plan.EXPIRY_BUFFER_DAYS:
            # The hard deadline, not a preference: a contract held into expiry
            # is exercised if it finishes a cent in the money, which turns an
            # option trade into a share position nobody sized.
            note = (
                "expires today — an ITM contract is exercised at the close"
                if days_left <= 0
                else f"{days_left:.0f}d to expiry, inside the {exit_plan.EXPIRY_BUFFER_DAYS}d buffer"
            )
            return [self._close(symbol, held, price, "expiry", plan, note)]
        if plan.time_stop_hit(now):
            return [
                self._close(
                    symbol, held, price, "time_stop", plan,
                    f"held {plan.age_days(now):.1f}d > {plan.max_hold_days}d",
                )
            ]

        # Nothing has fired yet: the position is still working. The winner's
        # path is the one place a profit is taken before the target, and it
        # persists the plan itself — a bank that sells the last contract clears
        # it, and saving afterwards would write the cleared plan back.
        return self._manage_option_winner(symbol, plan, held, price)

    def _manage_option_winner(self, symbol: str, plan: exit_plan.ExitPlan, held: float, price: float) -> list[ExitAction]:
        """Take the profit once the contract is up 1R — it will not wait for 2R.

        A long option is the one position where waiting for the target is a
        decision to give money back: theta is charged every day and a contract
        that has doubled can halve before the next cycle. So at +1R — a premium
        50% above the debit — the gain is realised: half the contracts are sold
        (a single contract cannot be halved, so it is sold whole), and the stop
        on whatever is left moves up to the debit. The remainder then runs to
        the target with nothing left to lose: the share ladder's "bank half,
        move to breakeven" read in premium.

        Runs on every cycle the rest of the review did not close the position
        for, and banks only once: `partial_done` is what stops the second sale.
        """
        r = plan.r_multiple(price)
        if r < exit_plan.PARTIAL_AT_R or plan.partial_done:
            exit_plan.save(plan)
            return []
        quantity = plan.option_bank_quantity(held)
        if quantity <= 0:
            exit_plan.save(plan)
            return []

        action = self._sell(
            symbol,
            quantity,
            price,
            "partial",
            plan,
            f"{r:.2f}R — banking {quantity:g} of {held:g} contract(s) at {price:g}",
        )
        if action.quantity <= 0:
            # The exit did not fill — venue shut, wash refusal, quote gone.
            # Nothing was sold, so the rule still stands: the next cycle retries.
            exit_plan.save(plan)
            return [action]

        plan.partial_done = True
        remainder = max(held - action.quantity, 0.0)
        if remainder <= DUST_QTY:
            # The whole position was the bank; there is no contract left to manage.
            exit_plan.clear(symbol)
            return [action]
        # What is left can now only be given back as a winner: the stop is the
        # debit, so a contract that turns round exits at zero rather than at a
        # loss this plan never agreed to.
        plan.stop = round(plan.entry, 4)
        exit_plan.record(plan, f"banked {action.quantity:g} at {r:.2f}R; stop → {plan.stop:g}")
        exit_plan.save(plan)
        return [action]

    def _adopt_option(self, position, symbol: str, price: float) -> exit_plan.ExitPlan | None:
        """Give a contract we did not open the same premium stop and target.

        The venue's `avg_entry_price` is per share while every option number in
        this system is per contract, so the entry is multiplied exactly once —
        here, at the boundary where the venue's number comes in.
        """
        entry_per_share = position.avg_entry_price or (price / CONTRACT_MULTIPLIER)
        entry = round(entry_per_share * CONTRACT_MULTIPLIER, 4)
        if entry <= 0:
            return None
        plan = exit_plan.ExitPlan(
            symbol=symbol,
            side="buy",
            entry=entry,
            stop=round(entry * (1.0 - exit_plan.OPTION_STOP_R), 4),
            target=round(entry * (1.0 + exit_plan.OPTION_TARGET_R), 4),
            atr=round(entry * exit_plan.OPTION_DAILY_MOVE, 6),
            risk_per_unit=round(entry * exit_plan.OPTION_STOP_R, 6),
            quantity=abs(position.quantity),
            opened_at=datetime.now(timezone.utc).isoformat(),
            # Unknown age, so no time stop; the expiry date is read off the
            # symbol and is a hard deadline whenever it was opened.
            max_hold_days=0,
            peak=round(price, 4),
            instrument="option",
            expiry=self._expiry_of(symbol),
        )
        exit_plan.record(plan, f"adopted at {price:g}; stop {plan.stop:g}, target {plan.target:g}")
        exit_plan.save(plan)
        return plan

    @staticmethod
    def _expiry_of(symbol: str) -> str | None:
        """The expiry date encoded in an OCC symbol, as an ISO date."""
        match = OCC_RE.match((symbol or "").strip().upper())
        if not match:
            return None
        try:
            expiry = datetime.strptime(match.group(2), "%y%m%d").replace(tzinfo=timezone.utc).date()
        except ValueError:
            return None
        return expiry.isoformat()

    def _days_to_expiry(self, symbol: str, plan: exit_plan.ExitPlan, now: datetime) -> float | None:
        """Calendar days left before the contract expires; None if unknown.

        Read from the plan when it carries one, otherwise from the symbol — a
        plan written before the expiry was persisted would otherwise leave the
        contract to be exercised.
        """
        raw = plan.expiry or self._expiry_of(symbol)
        if not raw:
            return None
        try:
            expiry = datetime.fromisoformat(str(raw)).date()
        except ValueError:
            return None
        # Compare dates, not instants: an expiry is a day, and "expires today"
        # means the day it expires, whatever the clock says.
        return float((expiry - now.date()).days)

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
        if remaining <= DUST_QTY:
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
        if quantity <= DUST_QTY:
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
                    # Crypto has no session so it needs gtc; a contract lives for
                    # one session so it must be day. The order stays a market
                    # order for the same reason: a limit that misses leaves the
                    # exit resting, and next cycle's retry would rest a second
                    # sell against contracts that are still held.
                    time_in_force="gtc" if "/" in symbol else "day",
                    # `price` is dollars per contract; the venue quotes a
                    # contract per share, and the paper broker fills at whatever
                    # price it is handed. This is the outbound half of the one
                    # conversion the platform allows — without it a paper option
                    # exit would fill 100× too high.
                    reference_price=(
                        price / CONTRACT_MULTIPLIER if is_option_symbol(symbol) else price
                    ),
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
        # Dust is not a position to protect, and the venue would refuse the order
        # anyway: an 8-decimal qty field renders 1e-09 as "0" and answers 422.
        if quantity <= DUST_QTY:
            return
        if is_option_symbol(symbol):
            # There is no resting leg to place: the venue refuses one on a
            # contract, and both brokers raise rather than pretend. The premium
            # stop is this agent's job on every cycle, so re-arming is a no-op
            # rather than a failure.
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

    def _closing(self, symbol: str) -> bool:
        """True when a market closing order is already working for `symbol`.

        Market orders only: a resting *limit* sell is the take-profit, which
        leaves the downside open and must never stop the stop from being armed.
        An unreadable book answers False — absence of evidence is not an exit,
        and the manager's own `_has_stop` guard is what keeps a blind book from
        doubling a stop.
        """
        return (working_close_coverage(self.broker, symbol) or 0.0) > 0.0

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
    def _mark_option(position) -> float | None:
        """A contract's mark, in dollars per contract.

        The venue values an option position in dollars (contracts × 100 × the
        per-share quote), so its market value over the contracts held is the
        debit unit the plan is written in. When the venue carries no valuation
        for the contract the chain's own mid is the fallback: a contract with no
        price is a contract whose stop, bank and target are never checked, and
        skipping it is how a winner quietly becomes worthless. There is
        deliberately no bar fallback — an OCC symbol is not a ticker any bar
        service can answer, and a synthetic close would be a price no one ever
        quoted.
        """
        quantity = abs(position.quantity)
        if quantity > 0 and position.market_value:
            return abs(position.market_value) / quantity
        return PositionManagerAgent._chain_mark(position.symbol)

    @staticmethod
    def _chain_mark(symbol: str) -> float | None:
        """The contract's quote from the chain, in dollars per contract.

        One cached request for the whole expiry, priced the way the entry was:
        mid of bid and ask, or the last print when only one side is quoted. Any
        failure is simply an absent mark — the caller skips the position, as it
        did before this fallback existed.
        """
        match = OCC_RE.match((symbol or "").strip().upper())
        expiry = PositionManagerAgent._expiry_of(symbol)
        if not match or not expiry:
            return None
        try:
            from ..services.market_data import options

            chain = options.quotes_for_expiry(match.group(1), expiry)
        except Exception:  # noqa: BLE001 — no quote is the same answer as no mark
            return None
        for contract in chain:
            if (contract.symbol or "").strip().upper() != symbol.strip().upper():
                continue
            if contract.bid and contract.ask:
                return round((contract.bid + contract.ask) / 2.0 * CONTRACT_MULTIPLIER, 4)
            if contract.last:
                return round(contract.last * CONTRACT_MULTIPLIER, 4)
            return None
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
                                # A contract's row is contracts at dollars per
                                # contract — the same units as the entry row, so
                                # realised P/L needs no unit check.
                                "instrument": plan.instrument or "equity",
                            }
                        ),
                    )
                )
                session.commit()
            finally:
                session.close()
        except Exception:  # noqa: BLE001 — the audit trail must not block an exit
            logger.warning("could not book exit for %s", symbol, exc_info=True)


