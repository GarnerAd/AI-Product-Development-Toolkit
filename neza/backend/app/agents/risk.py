"""The deterministic RiskAgent (pure Python — not an LLM, not overridable).

The orchestrator's only path from a TradeDecision to an order is `check()`.
Enforces daily-loss kill-switch, max-drawdown halt, market-hours, penny/volume
screens, trade caps, mandatory stop-loss placement, and per-position / sector /
total exposure limits.
"""
from __future__ import annotations

import math

from ..config import option_limit_overrides
from ..schemas.agent import (
    CONTRACT_MULTIPLIER,
    AgentRole,
    RiskContext,
    RiskDecision,
    RiskLimits,
    Side,
    TradeDecision,
    is_option_symbol,
    position_notional,
)
from .base import BaseAgent


class RiskAgent(BaseAgent):
    role = AgentRole.RISK

    def __init__(self, limits: RiskLimits | None = None) -> None:
        super().__init__("RiskAgent")
        # The option money caps come from the environment when no limits are
        # handed in: a per-idea budget is a share of NAV, so on a small account
        # the schema default can be smaller than one contract's debit.
        self.limits = limits or RiskLimits(**option_limit_overrides())

    @staticmethod
    def _current_quantity(ctx: RiskContext, symbol: str) -> int:
        for position in ctx.positions:
            if position.symbol == symbol:
                return position.quantity
        return 0

    @staticmethod
    def _others_gross(ctx: RiskContext, *, sector: str | None = None, exclude: str | None = None) -> float:
        total = 0.0
        for position in ctx.positions:
            if exclude is not None and position.symbol == exclude:
                continue
            if sector is not None and position.sector != sector:
                continue
            total += position_notional(position.symbol, position.quantity, position.price)
        return total

    def _deny(self, decision: TradeDecision, reason: str, *, halt: bool = False, halt_reason: str | None = None, details: dict | None = None) -> RiskDecision:
        return RiskDecision(
            approved=False,
            reasons=[reason],
            symbol=decision.symbol,
            side=decision.side,
            quantity=0,
            stop_loss=decision.stop_loss,
            target=decision.target,
            atr=decision.atr,
            risk_per_unit=decision.risk_per_unit,
            instrument=decision.instrument,
            option=decision.option,
            halt_trading=halt,
            halt_reason=halt_reason,
            details=details or {},
        )

    @staticmethod
    def _fit_quantity(raw: float, symbol: str) -> float:
        """Largest tradable size that does not exceed `raw`.

        Equity shares are whole; crypto keeps 8 decimals. Both round *down*.
        Rounding up pushes the order a hair past the cap it was just fitted to,
        and the cap check then refuses the whole thing — turning a size that
        fits into "position limit check failed".
        """
        if "/" in symbol:
            return math.floor(raw * 1e8) / 1e8
        # The epsilon absorbs float dust: a room of `3 × $5.55` divided by
        # $5.55 can land a hair under 3, and flooring that to 2 would refuse a
        # size that fits exactly (the contract cap, to the cent).
        return float(math.floor(raw + 1e-9))

    @staticmethod
    def _negotiate(decision: TradeDecision, affordable_value: float, *, reason: str) -> RiskDecision:
        """Refuse the size, but name the size that would fit.

        The limits are not up for discussion; the *quantity* is. Telling the
        decision agent "this much is available" lets it come back with a trade
        that can actually be placed, instead of the cycle dying on a number the
        caps were never going to allow.
        """
        price = decision.price
        max_q = affordable_value / price if price > 0 else 0.0
        max_q = RiskAgent._fit_quantity(max_q, decision.symbol)
        return RiskDecision(
            approved=False,
            reasons=[reason],
            symbol=decision.symbol,
            side=decision.side,
            quantity=0,
            stop_loss=decision.stop_loss,
            target=decision.target,
            atr=decision.atr,
            risk_per_unit=decision.risk_per_unit,
            instrument=decision.instrument,
            option=decision.option,
            details={
                "negotiable": max_q > 0,
                "max_quantity": max_q,
                "requested_quantity": decision.quantity,
            },
        )


    @staticmethod
    def _option_premium_held(ctx: RiskContext, exclude: str | None = None) -> float:
        """Premium already committed to option positions in the book.

        A position's `price` is the venue's per-share premium — the same unit as
        its `avg_entry_price` and the one the terminal shows — so the premium
        the book has at risk is `quantity × price × 100`. Anything that is not
        an OCC symbol is skipped: a share position is not option exposure,
        whatever it was bought alongside.
        """
        total = 0.0
        for position in ctx.positions:
            if not is_option_symbol(position.symbol):
                continue
            if exclude is not None and position.symbol == exclude:
                continue
            total += position_notional(position.symbol, position.quantity, position.price)
        return total

    def _check_option(self, decision: TradeDecision, ctx: RiskContext, reasons: list[str], details: dict) -> RiskDecision:
        """The gate for a long-premium option idea.

        None of the share screens describe a contract: there is no listing-price
        floor (a $0.80 premium is ordinary), the underlying's share volume says
        nothing about the contract's liquidity (open interest does, and the
        selector enforced it), and size is counted in whole contracts. What
        does carry over is the money. The debit *is* the risk — a long option
        cannot lose more than it cost — so the premium and exposure caps are
        measured in debit dollars, and that is what a partial approval
        negotiates down by.

        Fails closed throughout: an option decision missing any of the evidence
        this gate needs is refused rather than filled in from a default.
        """
        limits = self.limits
        spec = decision.option

        # Fail closed on the switch itself. The deployment flag can arm this
        # code path while the limits have not armed the instrument; a trade must
        # never be approved by a limit that was never switched on.
        if not limits.options_enabled:
            return self._deny(decision, "options are disabled in the risk limits")
        if spec is None:
            return self._deny(decision, "option decision carries no contract selection")
        if not is_option_symbol(decision.symbol) or decision.symbol != spec.contract:
            return self._deny(
                decision,
                f"{decision.symbol} is not the OCC contract this decision selected ({spec.contract})",
            )
        # Long premium only. The short side loses more than it can be paid, and
        # it is margin the account does not have; nothing here can size one.
        if decision.side != Side.BUY:
            return self._deny(decision, "only long-premium option orders are supported (side must be BUY)")
        if spec.right not in ("call", "put"):
            return self._deny(decision, f"option right {spec.right!r} is neither 'call' nor 'put'")

        cost = float(spec.cost or 0.0)
        if cost <= 0:
            return self._deny(decision, "selected contract has no positive debit")
        # `decision.price` is what the size was derived from. If it is not the
        # debit the selector quoted, one of the two is stale and every R
        # multiple downstream would be computed against the wrong entry.
        if abs(decision.price - cost) > max(0.01, cost * 0.01):
            return self._deny(
                decision,
                f"decision price {decision.price:.2f} is not the selected debit {cost:.2f}",
            )

        # Time to expiry is the one part of a selection that moves on its own: a
        # plan written with 8 days left is a 3-day lottery ticket by the time
        # the loop retries it, and an ITM contract left to expire is assigned.
        if spec.dte < limits.min_option_dte:
            return self._deny(
                decision,
                f"{decision.symbol} has {spec.dte:d}d to expiry, below the {limits.min_option_dte}d minimum",
            )

        # A contract is indivisible: a fractional one cannot be sent, and
        # flooring here would silently change what was just negotiated.
        if float(decision.quantity) != math.floor(decision.quantity):
            return self._deny(decision, f"option size {decision.quantity:g} is not a whole number of contracts")
        quantity = float(decision.quantity)
        if quantity <= 0:
            return self._deny(decision, "resulting order size is zero")

        if ctx.trades_today >= limits.max_trades_per_day:
            return self._deny(decision, f"max trades per day ({limits.max_trades_per_day}) reached")

        # A long option's stop is a premium stop *below* the debit — the plan's
        # −50% level. Requiring it keeps the position manager's exit rule armed
        # on the same terms as an equity's; a stop above the debit would exit
        # the position the moment it opened.
        if limits.require_stop_loss:
            if decision.stop_loss is None or decision.stop_loss <= 0:
                return self._deny(decision, "mandatory premium stop is missing")
            if decision.stop_loss >= decision.price:
                return self._deny(decision, "premium stop must be below the debit for a long option")

        return self._option_caps(decision, ctx, cost, quantity, reasons, details)

    def _option_caps(self, decision: TradeDecision, ctx: RiskContext, cost: float, quantity: float, reasons: list[str], details: dict) -> RiskDecision:
        """Premium, exposure and buying-power caps for a sized option order.

        Split from `_check_option` so both halves stay readable: what is above
        decides whether the contract is one we may own at all, this half how
        much of it the account can carry. Every refusal here is negotiable —
        the idea stands, the size is wrong — so each one names the room.
        """
        limits = self.limits

        # Contracts per idea, whatever the premium cap would allow. Without it a
        # cheap far-dated contract would be sized on budget alone.
        if quantity > limits.max_option_contracts:
            return self._negotiate(
                decision,
                limits.max_option_contracts * cost,
                reason=f"option size exceeds the {limits.max_option_contracts}-contract cap",
            )

        # Premium at risk on one idea: the whole debit can be lost, so this is
        # the loss the idea is sized to, not a stop distance.
        if quantity * cost > limits.max_option_premium_pct * ctx.nav:
            return self._negotiate(
                decision,
                limits.max_option_premium_pct * ctx.nav,
                reason=(
                    f"option premium ${quantity * cost:,.0f} exceeds "
                    f"{limits.max_option_premium_pct:.1%} of NAV"
                ),
            )

        # Total option premium the book may carry. Held premium is counted at
        # what the contracts are worth now — the number the venue would report
        # if the book were liquidated — because a stale cost basis would
        # understate a position that has run.
        held = self._option_premium_held(ctx, exclude=decision.symbol)
        exposure_room = limits.max_options_exposure_pct * ctx.nav - held
        if quantity * cost > exposure_room:
            if exposure_room <= 0:
                return self._deny(
                    decision,
                    f"option exposure ${held:,.0f} is already at {limits.max_options_exposure_pct:.0%} of NAV",
                )
            return self._negotiate(
                decision,
                exposure_room,
                reason=f"option exposure would exceed {limits.max_options_exposure_pct:.0%} of NAV",
            )

        # Buying power. Only a buy can overspend, and it spends exactly the
        # debit; the crypto fee reserve is a venue quirk of another instrument.
        if ctx.cash is not None and quantity * cost > ctx.cash * 0.999:
            if ctx.cash * 0.999 < limits.min_notional:
                return self._deny(
                    decision,
                    f"insufficient buying power (${ctx.cash:.2f} available) for {decision.symbol}",
                )
            return self._negotiate(
                decision,
                ctx.cash * 0.999,
                reason=f"insufficient buying power (${ctx.cash:.2f} available) for {decision.symbol}",
            )

        # The venue's own minimum. A debit below it is an order the broker will
        # refuse, so "approved" would only be a rejection one step later.
        if quantity * cost < limits.min_notional:
            return self._deny(
                decision,
                f"order premium ${quantity * cost:.2f} is below the ${limits.min_notional:.0f} minimum order",
            )

        return RiskDecision(
            approved=True,
            reasons=reasons,
            symbol=decision.symbol,
            side=decision.side,
            quantity=quantity,
            stop_loss=decision.stop_loss,
            target=decision.target,
            atr=decision.atr,
            risk_per_unit=decision.risk_per_unit,
            instrument="option",
            option=decision.option,
            details=details,
        )

    def check(self, decision: TradeDecision, ctx: RiskContext) -> RiskDecision:
        limits = self.limits
        reasons: list[str] = []
        details: dict = {}

        # 0. A non-positive NAV means the account cannot be valued, so every
        # percentage limit below is meaningless. Refuse rather than size against it.
        if ctx.nav <= 0:
            return self._deny(
                decision,
                f"NAV {ctx.nav:.2f} is not positive; cannot size trades",
                halt=True,
                halt_reason="invalid_nav",
            )

        # 1. Daily-loss kill switch (halts all trading for the day).
        loss_limit = limits.max_daily_loss_pct * ctx.nav
        if ctx.daily_pnl < -loss_limit:
            return self._deny(decision, "daily loss breached limit — trading halted", halt=True, halt_reason="daily_loss")

        # 2. Max drawdown (halt until manually reset).
        if ctx.drawdown <= -limits.max_drawdown_pct:
            return self._deny(decision, f"drawdown {ctx.drawdown:.1%} breached limit", halt=True, halt_reason="max_drawdown")

        # 3. Market hours. Crypto trades continuously; this gate is an equity
        # session check, so it must not veto a crypto trade at the weekend.
        is_crypto = "/" in decision.symbol
        if not ctx.market_open and not is_crypto:
            return self._deny(decision, "outside market hours")

        # 3b. An option is a different instrument, not a different price. From
        # here the share screens (price floor, share volume) and the notional
        # caps below would all be measuring the wrong quantity, so a contract
        # takes its own path — one that measures money in premium and size in
        # whole contracts.
        if decision.instrument == "option":
            return self._check_option(decision, ctx, reasons, details)

        # 4. Penny stock / minimum price (equities only — XRP at 0.78 is not a
        # penny stock, and $5 is an equity-listing heuristic).
        if not is_crypto and (ctx.last_price <= 0 or ctx.last_price < limits.min_price):
            return self._deny(decision, f"price {ctx.last_price:.2f} below minimum {limits.min_price:.2f}")

        # 5. Minimum liquidity. Equity share volume, crypto's coin-denominated
        # volume is not comparable. The share count is a proxy calibrated on a
        # $5 stock, so a high-priced ETF that trades $6M a day on 68k shares
        # fails it while a $5 stock clearing $1.9M passes: a name clears on
        # either the share count or the dollar volume.
        if not is_crypto:
            dollar_volume = ctx.avg_volume * ctx.last_price
            if ctx.avg_volume < limits.min_avg_volume and dollar_volume < limits.min_dollar_volume:
                return self._deny(
                    decision,
                    f"avg volume {ctx.avg_volume:,} shares (${dollar_volume:,.0f}/day) below "
                    f"minimum {limits.min_avg_volume:,} shares / ${limits.min_dollar_volume:,.0f}",
                )

        # 6. Max trades per day.
        if ctx.trades_today >= limits.max_trades_per_day:
            return self._deny(decision, f"max trades per day ({limits.max_trades_per_day}) reached")

        # 7. Mandatory, correctly-placed stop-loss. A zero or negative stop is
        # not a stop, so it is treated the same as a missing one.
        if limits.require_stop_loss:
            if decision.stop_loss is None or decision.stop_loss <= 0:
                return self._deny(decision, "mandatory stop-loss is missing")
            if decision.side == Side.BUY and decision.stop_loss >= decision.price:
                return self._deny(decision, "stop-loss must be below entry for a buy")
            if decision.side == Side.SELL and decision.stop_loss <= decision.price:
                return self._deny(decision, "stop-loss must be above entry for a sell")

        # 8. Per-position cap (reduce size when possible, reject if already over).
        price = decision.price
        cur_qty = self._current_quantity(ctx, decision.symbol)
        cur_val = cur_qty * price  # signed: negative when short
        pos_limit = limits.max_position_pct * ctx.nav
        sign = 1.0 if decision.side == Side.BUY else -1.0
        new_val = cur_val + sign * decision.quantity * price

        if abs(new_val) > pos_limit:
            # Largest size whose resulting exposure stays within the cap,
            # measured on the absolute position value. Crypto is fractional, so
            # flooring it to whole coins would round a real 0.018 ETH add-on
            # down to zero and manufacture a rejection.
            if decision.side == Side.BUY:
                max_q = (pos_limit - cur_val) / price
            else:
                max_q = (pos_limit + cur_val) / price
            if max_q <= 0:
                return self._deny(decision, f"position limit {limits.max_position_pct:.0%} reached for {decision.symbol}")
            quantity = self._fit_quantity(max_q, decision.symbol)
            reasons.append(f"size reduced to {quantity:g} for position limit")
            details["quantity_reduced"] = True
            details["requested_quantity"] = decision.quantity
            new_val = cur_val + sign * quantity * price
            # Verify the reduced order respects the cap. floor() should prevent an
            # overshoot, but a breach here would be real, so fail closed.
            if abs(new_val) > pos_limit + 1e-9:
                return self._deny(decision, f"position limit check failed for {decision.symbol}")
        else:
            quantity = decision.quantity

        if quantity <= 0:
            return self._deny(decision, "resulting order size is zero")

        # 8a. Buying power. The broker refuses an order the account cannot fund
        # (Alpaca 403 "insufficient balance"), and the loop kept re-deciding the
        # same unfundable buy every tick while the broker rejected it. Negotiate
        # down to what the cash can cover; deny when nothing fits. Sells free
        # cash, so only buys are screened. `cash` unknown (None) skips the check.
        if decision.side == Side.BUY and ctx.cash is not None:
            # Crypto spends from a wallet pool Alpaca reports separately from
            # cash (a 403 "available" figure the loop learns); when that is
            # known, the smaller number is what a crypto buy can really use.
            budget = ctx.cash
            if is_crypto and ctx.crypto_cash is not None:
                budget = min(budget, ctx.crypto_cash)
            # Alpaca's crypto check adds a fee reserve on top of the notional
            # (a $35.70 order asked for $36.63 — ~2.6%), so crypto gets a 3%
            # buffer; equities fill against the notional itself.
            affordable = budget * (0.97 if is_crypto else 0.999)
            if quantity * price > affordable:
                if affordable < limits.min_notional:
                    return self._deny(
                        decision,
                        f"insufficient buying power (${budget:.2f} available) for {decision.symbol}",
                    )
                return self._negotiate(
                    decision,
                    affordable,
                    reason=f"insufficient buying power (${budget:.2f} available) for {decision.symbol}",
                )

        # 8b. Smallest order the venue will actually accept. A cap that leaves
        # $1.30 of room has left *no* room: the broker answers such an order
        # with 403 "cost basis must be >= minimal amount of order 10", and the
        # cycle dies on a rejection the risk agent had already approved. Deny
        # here instead, naming the room, so the decision agent moves on to its
        # next candidate rather than the dust order being "approved".
        notional = quantity * price
        if notional < limits.min_notional:
            if details.get("quantity_reduced"):
                return self._deny(
                    decision,
                    f"position limit {limits.max_position_pct:.0%} leaves ${notional:.2f} of room for "
                    f"{decision.symbol}, below the ${limits.min_notional:.0f} minimum order",
                )
            return self._deny(
                decision,
                f"order notional ${notional:.2f} is below the ${limits.min_notional:.0f} minimum order",
            )

        # 9. Sector exposure. Over the cap means the size is wrong, not that the
        # idea is: say how much would fit and let the decision agent retry.
        sector_others = self._others_gross(ctx, sector=decision.sector, exclude=decision.symbol)
        sector_room = limits.max_sector_exposure_pct * ctx.nav - sector_others - abs(cur_val)
        if sector_others + abs(new_val) > limits.max_sector_exposure_pct * ctx.nav:
            if sector_room <= 0:
                return self._deny(decision, f"sector exposure exceeds {limits.max_sector_exposure_pct:.0%}")
            return self._negotiate(
                decision,
                sector_room,
                reason=f"sector exposure would exceed {limits.max_sector_exposure_pct:.0%}",
            )

        # 10. Total exposure (same treatment as the sector cap).
        total_others = self._others_gross(ctx, exclude=decision.symbol)
        total_room = limits.max_total_exposure_pct * ctx.nav - total_others - abs(cur_val)
        if total_others + abs(new_val) > limits.max_total_exposure_pct * ctx.nav:
            if total_room <= 0:
                return self._deny(decision, f"total exposure exceeds {limits.max_total_exposure_pct:.0%}")
            return self._negotiate(
                decision,
                total_room,
                reason=f"total exposure would exceed {limits.max_total_exposure_pct:.0%}",
            )

        return RiskDecision(
            approved=True,
            reasons=reasons,
            symbol=decision.symbol,
            side=decision.side,
            quantity=quantity,
            stop_loss=decision.stop_loss,
            target=decision.target,
            atr=decision.atr,
            risk_per_unit=decision.risk_per_unit,
            instrument=decision.instrument,
            option=decision.option,
            details=details,
        )
