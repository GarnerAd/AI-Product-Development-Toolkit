"""The deterministic RiskAgent (pure Python — not an LLM, not overridable).

The orchestrator's only path from a TradeDecision to an order is `check()`.
Enforces daily-loss kill-switch, max-drawdown halt, market-hours, penny/volume
screens, trade caps, mandatory stop-loss placement, and per-position / sector /
total exposure limits.
"""
from __future__ import annotations

import math

from ..schemas.agent import AgentRole, RiskContext, RiskDecision, RiskLimits, Side, TradeDecision
from .base import BaseAgent


class RiskAgent(BaseAgent):
    role = AgentRole.RISK

    def __init__(self, limits: RiskLimits | None = None) -> None:
        super().__init__("RiskAgent")
        self.limits = limits or RiskLimits()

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
            total += abs(position.quantity * position.price)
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
        return float(math.floor(raw))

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
            details={
                "negotiable": max_q > 0,
                "max_quantity": max_q,
                "requested_quantity": decision.quantity,
            },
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
            details=details,
        )
