"""DecisionAgent — resolves conflicts between gated proposals and sizes trades.

Inputs: the analyst report (including its per-symbol news read), the full set of
gate-passing proposals, and the current portfolio. It dedupes proposals per
symbol, vetoes disallowed trades (a name already at its cap, a sell with nothing
held, a buy into an event-risk headline), and emits a single final
`TradeDecision`.

Sizing is risk-first: the stop distance is the volatility-scaled R, and the
position is sized so a stop-out costs a fixed fraction of NAV. The old formula
(4–8% of NAV regardless of volatility) meant a sleepy utility and a 3%-daily-vol
crypto pair carried the same dollar risk, which is not a risk limit at all.

`decide()` also accepts `exclude`, so the orchestrator can ask for the
next-best candidate when Risk rejects a pick outright — the agents negotiate
rather than abandoning the whole cycle over one blocked name.
"""
from __future__ import annotations

from ..schemas.agent import (
    SINGLE_NAME_CAP,
    AgentRole,
    AnalystReport,
    PortfolioSnapshot,
    RiskDecision,
    Side,
    StrategyProposal,
    TradeDecision,
)
from ..services import exit_plan
from .base import BaseAgent

# A name with this much bad news is not a dip, it is a falling knife. Below the
# threshold the score only tilts size; at or below it the buy is refused.
NEWS_VETO = -0.35
# A genuinely favourable read earns a small confidence bump — never a size
# multiplier, because the keyword scorer is a hint, not an edge.
NEWS_BOOST = 0.35
NEWS_BOOST_SIZE = 0.05



class DecisionAgent(BaseAgent):
    role = AgentRole.DECISION

    def decide(
        self,
        report: AnalystReport,
        proposals: list[StrategyProposal],
        portfolio: PortfolioSnapshot,
        prices: dict[str, float],
        market_open: bool = True,
        exclude: set[str] | None = None,
    ) -> TradeDecision | None:
        exclude = exclude or set()

        # 1. Dedupe: one proposal per symbol (highest confidence wins).
        best: dict[str, StrategyProposal] = {}
        for proposal in proposals:
            cur = best.get(proposal.symbol)
            if cur is None or proposal.confidence > cur.confidence:
                best[proposal.symbol] = proposal

        # 1b. News: a favourable read lifts confidence, which raises both the
        # chance of being picked and the size; an unfavourable one or an event
        # risk vetoes the entry outright.
        tuned: dict[str, StrategyProposal] = {}
        news_note: dict[str, str] = {}
        for symbol, proposal in best.items():
            score = report.news_scores.get(symbol)
            flag = report.news_flags.get(symbol)
            if proposal.side == Side.BUY and flag:
                news_note[symbol] = f"{symbol} blocked: news event risk ({flag})"
                continue
            if proposal.side == Side.BUY and score is not None and score <= NEWS_VETO:
                news_note[symbol] = f"{symbol} blocked: news score {score:+.2f}"
                continue
            if proposal.side == Side.BUY and score is not None and score >= NEWS_BOOST:
                proposal = proposal.model_copy(
                    update={"confidence": round(min(0.95, proposal.confidence + NEWS_BOOST_SIZE), 3)}
                )
                news_note[symbol] = f"{symbol} news {score:+.2f} lifts confidence"
            tuned[symbol] = proposal

        # 2. Conflict / veto rules against current holdings.
        held = {pos.symbol: pos.quantity for pos in portfolio.positions}
        held_value = {pos.symbol: abs(pos.quantity * pos.price) for pos in portfolio.positions}
        candidates: list[StrategyProposal] = []
        vetoes: list[str] = list(news_note.values())
        for proposal in tuned.values():
            qty = held.get(proposal.symbol, 0)
            value = held_value.get(proposal.symbol, 0.0)
            if proposal.symbol in exclude:
                # Risk refused this name hard; the orchestrator asked for the
                # next-best idea instead of ending the cycle here.
                vetoes.append(f"{proposal.symbol} excluded after a risk rejection")
            # A BUY is vetoed only when the name is already at/above the single-name
            # cap. RiskAgent enforces the same 25% bound on the combined size, so a
            # small (dust) holding must not block accumulating a viable candidate.
            elif proposal.side == Side.BUY and qty > 0 and value >= SINGLE_NAME_CAP * portfolio.nav:
                vetoes.append(f"{proposal.symbol} already at the single-name cap ({qty})")
            elif proposal.side == Side.SELL and qty >= 0:
                vetoes.append(f"{proposal.symbol} nothing to sell (held {qty})")
            else:
                candidates.append(proposal)

        # 3. When the equity market is closed, an equity pick can never fill —
        # RiskAgent rejects it outright — so prefer a crypto candidate that CAN
        # fill 24/7. This keeps the loop productive overnight instead of wasting
        # every pick on a name the risk gate will (correctly) block.
        if not market_open:
            crypto = [c for c in candidates if "/" in c.symbol]
            if crypto:
                candidates = crypto

        if not candidates:
            return None  # vetoed everything

        # 4. Pick the highest-confidence surviving candidate and size it.
        pick = max(candidates, key=lambda p: p.confidence)
        # No live price means the position cannot be sized honestly. Refuse
        # rather than size against a placeholder that would make the quantity,
        # the stop, and the target all wrong for the real market.
        price = prices.get(pick.symbol)
        if price is None or price <= 0:
            return None

        news_score = report.news_scores.get(pick.symbol)
        plan = exit_plan.build(
            symbol=pick.symbol,
            price=price,
            nav=portfolio.nav,
            confidence=pick.confidence,
            side=pick.side.value,
            strategy_id=pick.strategy_id,
            max_hold_days=pick.expected_holding_days,
            news_score=news_score,
            target_weight=pick.target_weight,
        )
        if plan is None:
            return None

        risk_budget = plan.quantity * plan.risk_per_unit
        veto_note = f" · vetoed {len(vetoes)}" if vetoes else ""
        rationale = (
            f"{pick.strategy_id} on {pick.symbol} (conf {pick.confidence:.2f}) "
            f"· 1R = {plan.risk_per_unit:.4g} ({plan.atr / price:.1%} of price) "
            f"· risks {risk_budget / portfolio.nav:.2%} of NAV "
            f"· stop {plan.stop:.4g} / target {plan.target:.4g} (2.5R)"
            f"{veto_note}"
        )
        if news_note.get(pick.symbol):
            rationale = f"{rationale} · {news_note[pick.symbol]}"
        return TradeDecision(
            symbol=pick.symbol,
            sector=pick.sector,
            strategy_id=pick.strategy_id,
            side=pick.side,
            quantity=plan.quantity,
            price=price,
            stop_loss=plan.stop,
            target=plan.target,
            confidence=pick.confidence,
            rationale=rationale,
            atr=plan.atr,
            risk_per_unit=plan.risk_per_unit,
            max_hold_days=plan.max_hold_days,
            news_score=news_score,
        )

    def revise(self, decision: TradeDecision, risk: RiskDecision) -> TradeDecision | None:
        """Accept Risk's counter-offer when it permits a smaller version of the trade.

        The gate is deterministic and never negotiates a cap away; it can,
        however, say "not this size, but this much fits". Taking that offer keeps
        a viable idea alive instead of burning the cycle on a number the caps
        were never going to allow.
        """
        if risk.approved:
            return None
        if not risk.details.get("negotiable"):
            return None
        try:
            counter = float(risk.details.get("max_quantity") or 0.0)
        except (TypeError, ValueError):
            return None
        # A counter-offer at or above the request is not a reduction, and a
        # non-positive one is a rejection wearing a quantity.
        if counter <= 0 or counter >= decision.quantity:
            return None
        return decision.model_copy(
            update={
                "quantity": counter,
                "rationale": (
                    f"{decision.rationale}; resized {decision.quantity:g} → {counter:g} "
                    f"after Risk counter-offer ({'; '.join(risk.reasons[:2])})"
                ),
            }
        )
