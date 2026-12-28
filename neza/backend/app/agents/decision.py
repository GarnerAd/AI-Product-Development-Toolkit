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

An idea that asked for a contract is picked in its own lane. Confidence is the
gate's score for a *share* trade — one number per idea, produced by the rule
that would own the shares — and ranking the two expressions by it kept the
whole option path dark: the rule that wins this tape is a 5-day RSI reversal,
which never asks for a contract, so every idea that did ask was the runner-up.
The option lane is judged instead by what it would actually buy: a contract has
to exist inside that idea's own premium budget, the selector's spread,
open-interest and delta caps, and the mandate's contract cap. An idea whose
chain offers none hands the cycle back to the share pick, unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from ..schemas.agent import (
    DEFAULT_OPTION_MAX_CONTRACTS,
    DEFAULT_OPTION_PREMIUM_PCT,
    SINGLE_NAME_CAP,
    AgentRole,
    AnalystReport,
    OptionSpec,
    PortfolioSnapshot,
    RiskDecision,
    Side,
    StrategyProposal,
    TradeDecision,
    position_notional,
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

# Chain lookups the option lane may spend on one decision. Two: the lane's best
# idea and its runner-up, so one expensive underlying (a $400 stock's contract
# is far above what a small book's premium budget can pay) cannot starve a cheap
# one — and no more, because every miss is a chain fetch.
OPTION_LANE_TRIES = 2

# resolve(underlying, right, spot, max_cost, target_dte) → the chosen contract,
# or None. A callable rather than a direct import so the agent stays testable
# without a network, and so the chain is only fetched for the idea that won.
# `target_dte` is the proposal's expected holding period, so the expiry bought
# is the one that outlives the thesis rather than the front week.
if TYPE_CHECKING:  # pragma: no cover
    from ..services.market_data.options_select import Selection

    OptionResolver = Callable[[str, str, float, float, "int | None"], "Selection | None"]
else:
    OptionResolver = Callable


@dataclass(frozen=True)
class OptionMandate:
    """Permission and limits to express an idea in options this cycle.

    The orchestrator builds one only when BOTH switches agree (the deployment
    flag and the risk gate's own options block). No mandate means the option
    path is not reachable at all, which is the default.
    """

    resolve: OptionResolver
    premium_pct: float = DEFAULT_OPTION_PREMIUM_PCT
    max_contracts: int = DEFAULT_OPTION_MAX_CONTRACTS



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
        options: OptionMandate | None = None,
        sizing: dict[str, dict] | None = None,
    ) -> TradeDecision | None:
        exclude = exclude or set()

        # 0. What each rule has earned the right to risk this cycle
        # (`services/stake`): its bankroll and the tape's verdict as one
        # multiplier. A rule with nothing left to stake is not ranked last, it
        # is not in the cycle at all.
        def factor_for(proposal: StrategyProposal) -> float:
            return self._sizing(sizing, proposal.strategy_id)[0]

        proposals = [p for p in proposals if factor_for(p) > 0]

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
        held_value = {
            pos.symbol: position_notional(pos.symbol, pos.quantity, pos.price)
            for pos in portfolio.positions
        }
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

        # 4. Pick. Confidence ranks the ideas, weighted by what each rule has
        # actually earned: a rule whose bankroll doubled and whose tape agrees
        # outranks a fresh one on the same gate score, and a rule that is losing
        # its stake has to outscore it to be picked at all. How an idea is
        # *expressed* is a separate question, so an option idea is tried in its
        # own lane (4a) and the share pick is the lane whose winner takes the cycle.
        ranked = sorted(candidates, key=lambda p: p.confidence * factor_for(p), reverse=True)
        pick = ranked[0]

        # 4a. Options: when the deployment has armed them and a strategy asked
        # for that expression, the idea becomes a long call (for a buy thesis) or
        # a long put (for a bearish one). The strategy named the idea; the
        # selector names the contract. If no contract qualifies the idea is still
        # tradable in its underlying — the thesis was gated on the underlying —
        # so the share path below runs and says in the rationale why. A contract
        # can only fill in a session, so there is nothing to look up when shut.
        option_note = ""
        lane_idea = next((p for p in ranked if p.instrument == "option"), None)
        if options is not None and market_open and lane_idea is not None:
            expressed = self._option_lane(
                ranked, prices, portfolio, options, report.news_scores, vetoes, sizing
            )
            if expressed is not None:
                return expressed
            right = self._option_right(lane_idea)
            if lane_idea is pick:
                option_note = (
                    f" · no qualifying {right} contract for {pick.symbol} — traded underlying"
                )
            else:
                option_note = (
                    f" · option lane: no qualifying {right} contract for "
                    f"{lane_idea.symbol} — traded {pick.symbol} shares instead"
                )

        # 4b. The share path. No live price means the position cannot be sized
        # honestly. Refuse rather than size against a placeholder that would make
        # the quantity, the stop, and the target all wrong for the real market.
        price = prices.get(pick.symbol)
        if price is None or price <= 0:
            return None

        news_score = report.news_scores.get(pick.symbol)
        factor, size_note = self._sizing(sizing, pick.strategy_id)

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
            size_factor=factor,
        )
        if plan is None:
            return None

        risk_budget = plan.quantity * plan.risk_per_unit
        veto_note = f" · vetoed {len(vetoes)}" if vetoes else ""
        # The size is a claim the rule has earned, so the audit trail has to say
        # where the multiplier came from whenever it is not the ordinary 1.0.
        size_line = f" · sized {factor:.2f}× ({size_note})" if factor != 1.0 else ""
        rationale = (
            f"{pick.strategy_id} on {pick.symbol} (conf {pick.confidence:.2f}) "
            f"· 1R = {plan.risk_per_unit:.4g} ({plan.atr / price:.1%} of price) "
            f"· risks {risk_budget / portfolio.nav:.2%} of NAV "
            f"· stop {plan.stop:.4g} / target {plan.target:.4g} (2.5R)"
            f"{veto_note}{option_note}{size_line}"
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

    def _option_lane(
        self,
        ranked: list[StrategyProposal],
        prices: dict[str, float],
        portfolio: PortfolioSnapshot,
        mandate: OptionMandate,
        news_scores: dict[str, float],
        vetoes: list[str],
        sizing: dict[str, dict] | None = None,
    ) -> TradeDecision | None:
        """The best option expression this cycle can actually buy, or None.

        The lane is its own contest, ranked by the same confidence as the share
        field: an option idea's rivals are the other ideas, not the shares of
        its own underlying (there is one proposal per symbol, and the strategy
        already said how it wants that idea expressed). What the lane adds is the
        test a confidence ranking cannot make — a contract has to exist that
        this idea's own premium budget can pay for, inside the selector's delta,
        spread and open-interest caps and the mandate's contract cap. An idea
        whose chain offers none has no option expression today, and the caller
        falls back to the share pick with a note saying so.
        """
        ideas = [p for p in ranked if p.instrument == "option"][:OPTION_LANE_TRIES]
        for idea in ideas:
            spot = prices.get(idea.symbol)
            if spot is None or spot <= 0:
                continue  # no price, no delta, no honest contract
            expressed = self._express_in_options(
                idea,
                spot,
                portfolio,
                mandate,
                news_scores.get(idea.symbol),
                vetoes,
                self._sizing(sizing, idea.strategy_id)[0],
            )
            if expressed is None:
                continue
            if idea is not ranked[0]:
                # The audit trail has to say why a contract went on rather than
                # the share idea that outscored it: it is the lane, not the
                # confidence ranking, that decided this.
                expressed = expressed.model_copy(
                    update={
                        "rationale": (
                            f"{expressed.rationale} · option lane: {idea.symbol} "
                            f"(conf {idea.confidence:.2f}) expressed over "
                            f"{ranked[0].symbol} shares (conf {ranked[0].confidence:.2f})"
                        )
                    }
                )
            return expressed
        return None

    @staticmethod
    def _sizing(sizing: dict[str, dict] | None, strategy_id: str) -> tuple[float, str]:
        """The rule's claim on a normal position this cycle, and the words for it.

        No entry means no claim: the normal 1.0, exactly the size the loop took
        before there were bankrolls.
        """
        entry = (sizing or {}).get(strategy_id) or {}
        try:
            factor = float(entry.get("factor", 1.0))
        except (TypeError, ValueError):
            factor = 1.0
        return factor, str(entry.get("note") or "")

    @staticmethod
    def _option_right(pick: StrategyProposal) -> str:
        """Which right expresses the pick: an explicit preference, else mirrored.

        A long call and a long put are the same bet from opposite sides, so the
        thesis direction decides by default; a strategy that has a reason to
        want the other one says so on the proposal.
        """
        preferred = (pick.option_right or "").strip().lower()
        if preferred in {"call", "put"}:
            return preferred
        return "put" if pick.side == Side.SELL else "call"

    def _express_in_options(
        self,
        pick: StrategyProposal,
        spot: float,
        portfolio: PortfolioSnapshot,
        mandate: OptionMandate,
        news_score: float | None,
        vetoes: list[str],
        size_factor: float = 1.0,
    ) -> TradeDecision | None:
        """The option version of a gated idea, or None when none qualifies.

        Everything here is per contract: `price` is the debit of one contract,
        1R is half of it, and the size is whole contracts. The underlying's spot
        only ever enters as an input to the delta model.
        """
        right = self._option_right(pick)
        # The contract has to fit the budget this idea can actually spend, at
        # this confidence. Selecting one above it would only hand Risk a trade
        # it has to refuse.
        max_cost = exit_plan.option_premium_budget(
            nav=portfolio.nav,
            confidence=pick.confidence,
            premium_pct=mandate.premium_pct,
            target_weight=pick.target_weight,
            size_factor=size_factor,
        )
        if max_cost <= 0:
            return None
        # The expiry follows the thesis: a proposal that expects to hold for 30
        # days should not be handed the front week, whose contract would be
        # closed by its own expiry deadline two days before the idea resolved.
        hold_days = pick.expected_holding_days or None
        try:
            selection = mandate.resolve(pick.symbol, right, spot, max_cost, hold_days)
        except Exception:  # noqa: BLE001 — a chain outage is "no option today"
            return None
        if selection is None:
            return None

        plan = exit_plan.build_option(
            contract=selection.contract,
            cost=selection.cost,
            nav=portfolio.nav,
            confidence=pick.confidence,
            dte=selection.dte,
            expiry=selection.expiry,
            strategy_id=pick.strategy_id,
            news_score=news_score,
            target_weight=pick.target_weight,
            premium_pct=mandate.premium_pct,
            max_contracts=mandate.max_contracts,
            size_factor=size_factor,
        )
        if plan is None:
            return None

        debit = plan.quantity * plan.entry
        note = f" · vetoed {len(vetoes)}" if vetoes else ""
        rationale = (
            f"{pick.strategy_id} on {pick.symbol} (conf {pick.confidence:.2f}) → "
            f"{selection.contract} {right} {selection.strike:g} · delta {selection.delta:+.2f} "
            f"({selection.delta_source}) · {selection.dte} DTE "
            f"(hold {pick.expected_holding_days}d) · mid {selection.mid:.2f} "
            f"/ spread {selection.spread_pct:.1%} / OI {selection.open_interest} "
            f"· {plan.quantity:g} contract(s) risk {debit:.0f} = {debit / portfolio.nav:.2%} of NAV "
            f"· 1R = {plan.risk_per_unit:.0f} (debit {plan.entry:.0f}) "
            f"· max loss the whole debit{note}"
        )
        return TradeDecision(
            symbol=selection.contract,
            sector=pick.sector,
            strategy_id=pick.strategy_id,
            side=Side.BUY,   # long premium is a buy of the contract either way
            quantity=plan.quantity,
            price=plan.entry,
            stop_loss=plan.stop,
            target=plan.target,
            confidence=pick.confidence,
            rationale=rationale,
            atr=plan.atr,
            risk_per_unit=plan.risk_per_unit,
            max_hold_days=plan.max_hold_days,
            news_score=news_score,
            instrument="option",
            option=OptionSpec(
                underlying=selection.underlying,
                contract=selection.contract,
                expiry=selection.expiry,
                right=selection.right,
                strike=selection.strike,
                mid=selection.mid,
                cost=selection.cost,
                delta=selection.delta,
                delta_source=selection.delta_source,
                spread_pct=selection.spread_pct,
                open_interest=selection.open_interest,
                dte=selection.dte,
            ),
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
