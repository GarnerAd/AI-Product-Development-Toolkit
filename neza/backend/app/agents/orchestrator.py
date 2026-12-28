"""The central orchestrator running the trading loop.

Loop: Analyst -> Strategy -> Decision -> Risk (deterministic gate) -> Execution -> Monitor.
Every agent input/output is recorded as an AgentMessage in SQLite.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone

from ..config import get_settings
from ..schemas.agent import (
    AgentMessage,
    AgentRole,
    ExitAction,
    LoopResult,
    MarketSnapshot,
    OrderStatus,
    PortfolioSnapshot,
    Position,
    RiskContext,
    Side,
    TradeDecision,
    is_option_symbol,
    new_id,
    option_underlying,
    position_notional,
)
from ..services import universe as _universe
from ..services.market_data.calendar import us_market_open
from .base import BaseAgent
from .decision import DecisionAgent
from .execution import ExecutionAgent
from .manager import PositionManagerAgent
from .market_analyst import MarketAnalystAgent
from .monitor import MonitorAgent
from .risk import RiskAgent
from .strategy import StrategyAgent
from ..services.alerts.notify import notify
from ..services.control import is_kill_switch_active
from ..services.exits import record_stop_exits
from ..services import overrides, stake

logger = logging.getLogger(__name__)

# Alpaca's crypto wallet USD "available" is smaller than the account's cash
# (open crypto orders hold part of it) and the risk gate only sees
# cash/buying_power — so a crypto add the gate sized as affordable still gets
# 403'd. The rejection names the real figure; remember it briefly and let the
# gate size the next crypto buy to what the wallet can actually spend.
_CRYPTO_CASH_TTL = 900.0
_crypto_cash_ceiling: float | None = None
_crypto_cash_at = 0.0
_AVAILABLE_RE = re.compile(r'"available":\s*"([0-9.]+)"')


def _utc_hm(ts: float) -> str:
    """Epoch seconds as "HH:MM UTC" — wall-clock time in a log line, not a float."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M UTC")


def _learn_crypto_cash(symbol: str, reason: str | None) -> None:
    """Remember the crypto-USD available balance named in a broker 403."""
    global _crypto_cash_ceiling, _crypto_cash_at
    if not reason or "/" not in symbol or "insufficient balance" not in reason:
        return
    match = _AVAILABLE_RE.search(reason)
    if not match:
        return
    _crypto_cash_ceiling = float(match.group(1))
    _crypto_cash_at = time.monotonic()


def default_portfolio() -> PortfolioSnapshot:
    return PortfolioSnapshot(
        nav=1_000_000.0,
        positions=[
            Position(symbol="AAPL", sector="Technology", quantity=400, price=180.0),
            Position(symbol="MSFT", sector="Technology", quantity=200, price=420.0),
            Position(symbol="XOM", sector="Energy", quantity=800, price=110.0),
        ],
        daily_pnl=-6_000.0,
        drawdown=-0.04,
        trades_today=3,
    )


def default_market(market_open: bool | None = None) -> MarketSnapshot:
    """Snapshot of the universe with prices and liquidity.

    Session state comes from the exchange calendar so the risk gate's
    market-hours check is real; tests pass an explicit ``market_open`` to stay
    deterministic.
    """
    quotes: dict[str, dict] = {}
    for symbol, _sector in _universe.UNIVERSE:
        price = float(_universe.close_series(symbol).iloc[-1])
        quotes[symbol] = {"price": round(price, 2), "avg_volume": 10_000_000}
    return MarketSnapshot(
        market_open=us_market_open() if market_open is None else market_open,
        quotes=quotes,
    )


def _sector_of(symbol: str) -> str:
    for sym, sector in _universe.TRADABLE:
        if sym == symbol:
            return sector
    return "Other"


def _track_peak_equity(equity: float) -> float:
    """Persisted equity high-water mark.

    Drawdown is measured from the peak, and the peak has to survive restarts or
    every process start resets it — which is why the drawdown halt could never
    fire when it was hardcoded to 0.0.
    """
    if equity <= 0:
        return equity
    from ..services.flags import get_flag, set_flag

    raw = get_flag("equity_high_water")
    try:
        peak = float(raw) if raw else None
    except (TypeError, ValueError):
        peak = None
    # Seed on first sight, otherwise nothing is ever persisted until equity
    # happens to print a new high — which is what left the halt inert.
    if peak is None or equity > peak:
        set_flag("equity_high_water", f"{equity:.2f}")
        return equity
    return peak


def live_portfolio() -> PortfolioSnapshot:
    """The broker's real book, so the loop sizes against the account it trades.

    `default_portfolio()` is a fixed $1M demo book: right for deterministic
    tests, wrong for production, because a 7%-of-NAV request computed from a
    million dollars is a $70k order aimed at an account holding a few hundred.
    """
    from ..services import broker_book
    from ..services.market_data.bars import bar_symbol

    book = broker_book.snapshot()
    account = book["account"]
    today = datetime.now(timezone.utc).date().isoformat()
    # Count fills, not attempts: cancelled and rejected orders are not trades,
    # and counting them burned the daily cap on nothing.
    trades_today = sum(
        1
        for order in broker_book.order_views(limit=200)
        if (order.submitted_at or "").startswith(today) and order.filled_quantity > 0
    )
    equity = account.equity
    peak = _track_peak_equity(equity)
    drawdown = round(equity / peak - 1.0, 4) if peak > 0 and equity > 0 else 0.0

    # Spendable cash, not the balance: Alpaca's `buying_power` already excludes
    # what open orders hold back (a crypto stop reserves the coin balance, which
    # is why sizing against `cash` alone had every XRP add 403'd with
    # "available 25.17, balance 35.76"). On a margin account buying_power can
    # exceed cash, so the smaller of the two is the honest number.
    if getattr(account, "cash", None) is not None:
        power = getattr(account, "buying_power", None)
        cash = max(min(float(account.cash), float(power if power is not None else account.cash)), 0.0)
    else:
        cash = None

    crypto_cash = None
    if _crypto_cash_ceiling is not None and time.monotonic() - _crypto_cash_at < _CRYPTO_CASH_TTL:
        crypto_cash = _crypto_cash_ceiling

    return PortfolioSnapshot(
        nav=equity,
        cash=cash,
        crypto_cash=crypto_cash,
        positions=[
            Position(
                # Normalised to the market-data convention ("ETH/USD"), because
                # DecisionAgent compares these against proposal symbols to veto
                # re-buying what is already held. Alpaca says "ETHUSD", so an
                # unconverted symbol silently reads as "not held". An OCC symbol
                # is already in its own convention and is left exactly as it is.
                symbol=p.symbol if is_option_symbol(p.symbol)
                else bar_symbol(p.symbol, p.asset_class),
                # A contract is filed under its underlying's sector: the sector
                # cap is about the risk, and a call on a chipmaker is chipmaker
                # exposure however it is wrapped.
                sector=_sector_of(
                    option_underlying(p.symbol) or bar_symbol(p.symbol, p.asset_class)
                ),
                quantity=p.quantity,
                # Per-share premium for a contract, and the share price for
                # everything else; every dollar exposure computed from this
                # goes through `position_notional`, which applies the ×100.
                price=p.last_price,
            )
            # `owned`, not `positions`: a holding whose exit is already working
            # is off the screen's list but the money is still in it until the
            # fill, and the risk gate must size against what is actually held.
            for p in book["owned"]
        ],
        daily_pnl=account.day_pl or 0.0,
        drawdown=drawdown,
        trades_today=trades_today,
    )


def live_market(market_open: bool | None = None) -> MarketSnapshot:
    """Quotes priced from the live feeds instead of yesterday's close.

    Strategies still read historical closes for their signals — that is what
    momentum means — but the price used to size a trade and anchor its stop is
    the current one.
    """
    from ..services.market_data.alpaca_stream import get_live_quote_cache
    from ..services.market_data.bars import frames_for
    from ..services.market_data.crypto_stream import get_crypto_quote_cache

    live = {**get_live_quote_cache().snapshot(), **get_crypto_quote_cache().snapshot()}
    # One batched request for real volume; a constant here made the risk gate's
    # liquidity screen unable to reject anything.
    frames = frames_for([symbol for symbol, _ in _universe.TRADABLE])
    quotes: dict[str, dict] = {}
    for symbol, _sector in _universe.TRADABLE:
        quote = live.get(symbol)
        price = quote.price if quote else float(_universe.close_series(symbol).iloc[-1])
        frame = frames.get(symbol)
        avg_volume = (
            int(frame["volume"].tail(20).mean()) if frame is not None and len(frame) else 0
        )
        quotes[symbol] = {"price": round(price, 2), "avg_volume": avg_volume}
    return MarketSnapshot(
        market_open=us_market_open() if market_open is None else market_open,
        quotes=quotes,
    )


def live_portfolio_or_default() -> PortfolioSnapshot:
    """Prefer the real book; fall back to the demo book when the broker is down."""
    try:
        snapshot = live_portfolio()
        if snapshot.nav > 0:
            return snapshot
    except Exception:  # noqa: BLE001 — an unreachable broker must not stop the loop
        logger.warning("live portfolio unavailable; falling back to the demo book", exc_info=True)
    return default_portfolio()


class Orchestrator:
    def __init__(
        self,
        analyst: BaseAgent | None = None,
        strategy: BaseAgent | None = None,
        decision: BaseAgent | None = None,
        risk: RiskAgent | None = None,
        execution: BaseAgent | None = None,
        monitor: BaseAgent | None = None,
        manager: BaseAgent | None = None,
    ) -> None:
        self.analyst = analyst or MarketAnalystAgent()
        self.strategy = strategy or StrategyAgent()
        self.decision = decision or DecisionAgent()
        self.risk = risk or RiskAgent()
        self.execution = execution or ExecutionAgent()
        self.monitor = monitor or MonitorAgent()
        self.manager = manager or PositionManagerAgent()
        # (symbol, side) -> (price, quantity) of the last broker-rejected
        # attempt, so an identical retry is skipped instead of bounced again
        # every tick. Quantity is part of the key: after the risk gate
        # negotiates a smaller size the retry is a new order and must pass.
        self._last_rejection: dict[tuple[str, str], tuple[float, float]] = {}

    def manage_open(self, market: MarketSnapshot | None = None) -> list[ExitAction]:
        """Review the open book and trade the exits — nothing else.

        The full cycle re-runs every strategy backtest and the news model, so it
        cannot run every minute; the manager only needs fresh marks. This is
        what the fast exit tick calls, and it is the same `manager.manage` the
        cycle runs first: same stops, same premium ladder, same banking — just
        without the entry search behind it. News exits are the one thing left
        out, because the news model is part of what makes a full cycle slow;
        they still fire on the loop cadence.
        """
        if is_kill_switch_active():
            return []
        # Marks come from the live feeds, the same snapshot the cycle manages
        # against, so a fast tick and a loop tick can never disagree on price.
        market = market or live_market()
        prices = {sym: float(q.get("price", 100.0)) for sym, q in market.quotes.items()}
        try:
            exits = self.manager.manage(prices=prices, news_scores={})
        except Exception:  # noqa: BLE001 — managing positions must never kill the loop
            logger.warning("exit review failed; the loop will try again", exc_info=True)
            return []
        if exits:
            # Only a tick that actually traded is persisted: one row every
            # minute would bury the loop's own audit trail in bookkeeping.
            self._persist(
                AgentMessage(
                    run_id=new_id("exit"),
                    role=AgentRole.MANAGER,
                    agent_name=self.manager.name,
                    kind="output",
                    payload={"actions": [a.model_dump() for a in exits]},
                )
            )
        return exits

    def run_loop(self, portfolio: PortfolioSnapshot | None = None, market: MarketSnapshot | None = None) -> LoopResult:
        # Defaults come from the live book and live prices. Tests pass explicit
        # fixtures, which is the only way to keep a run deterministic.
        live_book = portfolio is None
        portfolio = portfolio or live_portfolio_or_default()
        market = market or live_market()
        run_id = new_id("run")
        messages: list[AgentMessage] = []
        exits: list[ExitAction] = []
        if is_kill_switch_active():
            return LoopResult(run_id=run_id, status="halted", trades_attempted=0, messages=messages)

        # Book protective stops that fired since the last run. Without this the
        # trade log shows an entry with no matching exit, and realised losses are
        # missing from the daily count.
        broker = getattr(self.execution, "broker", None)
        if broker is not None:
            try:
                record_stop_exits(broker)
            except Exception:  # noqa: BLE001 — reconciliation must not stop the loop
                logger.warning("stop-exit reconciliation failed", exc_info=True)

        def log(role: AgentRole, agent: BaseAgent, kind: str, payload: dict) -> None:
            msg = AgentMessage(run_id=run_id, role=role, agent_name=agent.name, kind=kind, payload=payload)
            messages.append(msg)
            self._persist(msg)

        # 1. Analyst
        log(AgentRole.ANALYST, self.analyst, "input", {"market": market.model_dump()})
        report = self.analyst.analyze(market)
        log(AgentRole.ANALYST, self.analyst, "output", {"report": report.model_dump()})

        prices = {sym: float(q.get("price", 100.0)) for sym, q in market.quotes.items()}

        # 2. Manager — review what is already open *before* looking for something
        # new. Exits free the capital, close the losers a stop cannot catch
        # (news, time, a stop that never reached the venue), and bank the winners
        # at +1R. Doing this after the entry would size a new trade against a book
        # that is about to change.
        try:
            exits = self.manager.manage(prices=prices, news_scores=report.news_scores)
        except Exception:  # noqa: BLE001 — managing positions must never kill the loop
            logger.warning("position manager failed; continuing to entries", exc_info=True)
            exits = []
        log(AgentRole.MANAGER, self.manager, "output", {"actions": [a.model_dump() for a in exits]})
        if exits and live_book:
            # The manager may have sold something; re-read the book so sizing and
            # the risk caps see the account as it is now.
            portfolio = live_portfolio_or_default()

        # 3. Strategy
        proposals = [self.strategy.propose(report, c) for c in report.watchlist]
        log(AgentRole.STRATEGY, self.strategy, "output", {"proposals": [p.model_dump() for p in proposals]})

        if not proposals:
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, messages=messages, exits=exits)

        passed = [p for p in proposals if p.backtest_passed]
        # A name the operator closed by hand is not the bot's to re-open. The
        # block is timed (services/overrides), so this is a stand-down rather
        # than a ban, and the log line says which symbol and until when — an
        # absent trade has to read as a decision, not as a broken loop. One
        # store read per cycle, not one per proposal.
        standdown = {b.symbol: b for b in overrides.blocks()}
        if standdown:
            kept = []
            for p in passed:
                block = standdown.get(overrides.key(p.symbol))
                if block is None:
                    kept.append(p)
                    continue
                logger.info(
                    "not entering %s: closed by the operator at %s, standing down until %s",
                    p.symbol,
                    _utc_hm(block.closed_at),
                    _utc_hm(block.until),
                )
            passed = kept
        # What each rule has earned the right to risk this cycle
        # (`services/stake`): its bankroll in R and the tape's verdict, as one
        # multiplier. Sizing and ranking both read it, and a rule with nothing
        # left to stake drops out entirely. A bookkeeping failure leaves the
        # default size: the bankroll is a reward system, not a kill switch.
        try:
            sizing = stake.sizing()
        except Exception:  # noqa: BLE001
            logger.warning("could not read the bankrolls; sizing at par", exc_info=True)
            sizing = {}

        if not passed:
            # No single-name idea survived the gate. The multi-symbol strategies
            # get their turn on the same tick: one leg per order, chosen by the
            # orchestrator from the gated basket book.
            legs = self._basket_legs(report)
            if legs:
                return self._run_basket_leg(
                    legs, portfolio, market, run_id, messages, exits, log, live_book, sizing
                )
            # Logged under STRATEGY, not RISK: RiskAgent never ran.
            log(AgentRole.STRATEGY, self.strategy, "output", {"gate": "no candidate passed the backtest gate"})
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, messages=messages, exits=exits)

        # 4. Decision (resolves conflicts among gated proposals; may veto everything).
        mandate = self._option_mandate()
        decision = self.decision.decide(
            report,
            passed,
            portfolio,
            prices,
            market_open=market.market_open,
            options=mandate,
            sizing=sizing,
        )
        log(AgentRole.DECISION, self.decision, "output", {"decision": decision.model_dump() if decision else None})
        if decision is None:
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, messages=messages, exits=exits)

        quote = market.quotes.get(decision.symbol, {})
        price = float(quote.get("price", 100.0))

        # 5. Risk — the deterministic, non-overridable gate — and the dialogue
        # that follows a refusal. Two things can happen before the idea is
        # abandoned: Risk names a size that fits and Decision accepts it, or the
        # name is refused outright and Decision puts up a different candidate.
        def ctx_for(d) -> RiskContext:
            # Crypto has no session, so the market-hours guard must not apply.
            # The quote lookup is keyed by the symbol actually being traded, and
            # an OCC symbol has no entry: for a contract the fallback `d.price`
            # is the debit, which is precisely what the option gate reads (its
            # caps are premium dollars — no share price, no underlying volume —
            # and it takes no view on the session), so a missing quote there is
            # harmless and only means "no share quote" for everything else.
            q = market.quotes.get(d.symbol, {})
            return RiskContext(
                nav=portfolio.nav,
                positions=portfolio.positions,
                daily_pnl=portfolio.daily_pnl,
                drawdown=portfolio.drawdown,
                trades_today=portfolio.trades_today,
                market_open=market.market_open or "/" in d.symbol,
                avg_volume=int(q.get("avg_volume", 0)),
                last_price=float(q.get("price", d.price)),
                cash=portfolio.cash,
                crypto_cash=portfolio.crypto_cash,
            )

        risk = self.risk.check(decision, ctx_for(decision))
        log(AgentRole.RISK, self.risk, "output", {"risk": risk.model_dump()})

        if not risk.approved and not risk.halt_trading:
            revised = self.decision.revise(decision, risk)
            if revised is not None:
                log(
                    AgentRole.DECISION,
                    self.decision,
                    "message",
                    {
                        "to": "risk",
                        "note": "accepting the counter-offer instead of dropping the trade",
                        "decision": revised.model_dump(),
                    },
                )
                decision = revised
                risk = self.risk.check(decision, ctx_for(decision))
                log(AgentRole.RISK, self.risk, "output", {"risk": risk.model_dump()})

        if not risk.approved and not risk.halt_trading:
            log(
                AgentRole.RISK,
                self.risk,
                "message",
                {
                    "to": "decision",
                    "note": "refused outright — asking for the next-best candidate",
                    "reasons": risk.reasons,
                },
            )
            alternative = self.decision.decide(
                report,
                passed,
                portfolio,
                prices,
                market_open=market.market_open,
                # Exclude the underlying as well: an option decision's symbol is
                # the contract, and excluding only that would let the same idea
                # come straight back as its underlying.
                exclude={decision.symbol}
                | ({decision.option.underlying} if decision.option else set()),
                options=mandate,
                sizing=sizing,
            )
            if alternative is not None:
                log(
                    AgentRole.DECISION,
                    self.decision,
                    "message",
                    {
                        "to": "risk",
                        "note": f"resubmitting {alternative.symbol} after {decision.symbol} was refused",
                        "decision": alternative.model_dump(),
                    },
                )
                decision = alternative
                risk = self.risk.check(decision, ctx_for(decision))
                log(AgentRole.RISK, self.risk, "output", {"risk": risk.model_dump()})

                # The alternative gets the same counter-offer treatment: an
                # affordable-but-too-big size (the crypto cash cap usually
                # lands here) should be resized, not abandoned.
                if not risk.approved and not risk.halt_trading:
                    retry = self.decision.revise(decision, risk)
                    if retry is not None:
                        log(
                            AgentRole.DECISION,
                            self.decision,
                            "message",
                            {
                                "to": "risk",
                                "note": "accepting the counter-offer for the alternative",
                                "decision": retry.model_dump(),
                            },
                        )
                        decision = retry
                        risk = self.risk.check(decision, ctx_for(decision))
                        log(AgentRole.RISK, self.risk, "output", {"risk": risk.model_dump()})

        if not risk.approved:
            if risk.halt_trading:
                self._set_flag(risk.halt_reason or "halt", "true")
                notify("trading_halt", f"{risk.halt_reason}: {' '.join(risk.reasons)}")
                return LoopResult(run_id=run_id, status="halted", trades_attempted=0, decision=decision, risk=risk, messages=messages, exits=exits)
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision, risk=risk, messages=messages, exits=exits)

        price = float(market.quotes.get(decision.symbol, {}).get("price", decision.price))

        # 6. Execution — skip an identical retry of what the broker just
        # rejected; it cannot fill this tick either.
        if self._blocked_retry(decision):
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision, risk=risk, messages=messages, exits=exits)
        fill = self.execution.execute(risk, price)
        log(AgentRole.EXECUTION, self.execution, "output", {"fill": fill.model_dump()})
        self._remember_attempt(decision, fill)
        if fill.status not in (OrderStatus.FILLED, OrderStatus.ACCEPTED):
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision, risk=risk, fill=fill, messages=messages, exits=exits)

        # Booked for both statuses: an accepted order is live at the broker and
        # fills moments later, so leaving it out is what let the ledger diverge
        # from the broker's book. The row carries `recorded_status` either way.
        self._record_trade(run_id, decision, risk, fill)

        # Persist the exit plan. The manager's whole vocabulary (breakeven at
        # +1R, half off at +1R, trail at +2R) is expressed in the R this entry
        # was risked in, and a restart must not lose it.
        if decision.side == Side.BUY:
            self._save_plan(decision, fill)

        # 7. Monitor — reconcile the book *after* the fill. Re-reading the live
        # book matters: comparing against the snapshot taken before the entry
        # would report the trade we just made as drift.
        if live_book:
            portfolio = live_portfolio_or_default()
        summary = self.monitor.monitor(portfolio)
        log(AgentRole.MONITOR, self.monitor, "output", {"summary": summary.model_dump()})

        return LoopResult(
            run_id=run_id,
            status="executed" if fill.status == OrderStatus.FILLED else "submitted",
            trades_attempted=1,
            decision=decision,
            risk=risk,
            fill=fill,
            messages=messages,
            exits=exits,
        )

    def _option_mandate(self):
        """The option mandate for this cycle, or None when options are not armed.

        Two switches have to agree: the deployment flag and the risk gate's own
        options block. A deployment can therefore arm the code path in staging
        and still have the gate refuse every option trade, and the other way
        round. Either one off means every idea is expressed in its underlying —
        exactly what the system did before options existed.
        """
        settings = get_settings()
        limits = getattr(self.risk, "limits", None)
        if not bool(getattr(settings, "options_enabled", False)):
            return None
        if limits is None or not getattr(limits, "options_enabled", False):
            return None

        from .decision import OptionMandate
        from ..services.market_data import options_select

        def resolve(
            underlying: str,
            right: str,
            spot: float,
            max_cost: float,
            target_dte: int | None = None,
        ):
            # The model delta needs the underlying's own realized vol, and a
            # synthetic series is not a vol — realized_volatility answers None
            # there, which makes the selector skip greeks-less contracts rather
            # than invent one.
            vol = options_select.realized_volatility(underlying)
            return options_select.select(
                underlying,
                spot,
                right,
                vol=vol,
                dte_min=limits.min_option_dte,
                dte_max=limits.max_option_dte,
                # The idea's holding period: the expiry bought is the one that
                # outlives the thesis, not the front week.
                target_dte=target_dte,
                min_open_interest=limits.min_option_open_interest,
                max_spread_pct=limits.max_option_spread_pct,
                max_cost=max_cost,
            )

        return OptionMandate(
            resolve=resolve,
            premium_pct=limits.max_option_premium_pct,
            max_contracts=limits.max_option_contracts,
        )

    def _basket_legs(self, report) -> list:
        """Gated basket legs, or [] when the feature is off or the agent has none.

        `basket_enabled` is the operator's off-switch: with it false the loop never
        asks for a basket book, whatever the strategies report.
        """
        if not bool(getattr(get_settings(), "basket_enabled", False)):
            return []
        propose = getattr(self.strategy, "propose_basket", None)
        if propose is None:
            return []
        try:
            legs = propose(report)
        except Exception:  # noqa: BLE001 — a failed basket must not kill the loop
            logger.warning("basket proposal failed; continuing without it", exc_info=True)
            return []
        return [
            leg
            for leg in legs
            if leg.backtest_passed
            and leg.target_weight > 0
            and not overrides.is_blocked(leg.symbol)
        ]

    def _run_basket_leg(
        self,
        legs: list,
        portfolio: PortfolioSnapshot,
        market: MarketSnapshot,
        run_id: str,
        messages: list,
        exits: list,
        log,
        live_book: bool,
        sizing: dict | None = None,
    ) -> LoopResult:
        """Trade ONE basket leg through the same Risk gate as a single-name entry.

        One order per leg per tick: the most under-filled leg is chosen, sized
        from its target weight by the same `exit_plan.build` the decision agent
        uses, and taken through `RiskAgent.check` (sector, position and total
        exposure caps all still apply) before execution.
        """
        from ..services import exit_plan

        prices = {sym: float(q.get("price", 100.0)) for sym, q in market.quotes.items()}
        held_value = {
            pos.symbol: position_notional(pos.symbol, pos.quantity, pos.price)
            for pos in portfolio.positions
        }

        leg = None
        plan = None
        for candidate in sorted(legs, key=lambda p: p.target_weight, reverse=True):
            price = prices.get(candidate.symbol)
            if not price or price <= 0:
                continue
            # The same claim on size the single-name path gets: a basket rule
            # that has doubled its bankroll bets more, one that has spent it
            # bets nothing.
            factor = float(((sizing or {}).get(candidate.strategy_id) or {}).get("factor", 1.0))
            candidate_plan = exit_plan.build(
                symbol=candidate.symbol,
                price=price,
                nav=portfolio.nav,
                confidence=candidate.confidence,
                side=candidate.side.value,
                strategy_id=candidate.strategy_id,
                max_hold_days=candidate.expected_holding_days,
                target_weight=candidate.target_weight,
                size_factor=factor,
            )
            if candidate_plan is None:
                continue
            # Already at size: this leg needs no order today.
            if held_value.get(candidate.symbol, 0.0) >= 0.9 * candidate_plan.quantity * price:
                continue
            leg, plan = candidate, candidate_plan
            break

        if leg is None or plan is None:
            log(
                AgentRole.STRATEGY,
                self.strategy,
                "output",
                {"basket": "every leg is already at target", "legs": [p.symbol for p in legs]},
            )
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, messages=messages, exits=exits)

        price = float(prices[leg.symbol])
        decision = TradeDecision(
            symbol=leg.symbol,
            sector=leg.sector,
            strategy_id=leg.strategy_id,
            side=leg.side,
            quantity=plan.quantity,
            price=price,
            stop_loss=plan.stop,
            target=plan.target,
            confidence=leg.confidence,
            rationale=(
                f"basket leg {leg.symbol}: {leg.strategy_id} target weight "
                f"{leg.target_weight:.2%} of a normal position · stop {plan.stop:.4g} / "
                f"target {plan.target:.4g} (2.5R)"
            ),
            atr=plan.atr,
            risk_per_unit=plan.risk_per_unit,
            max_hold_days=plan.max_hold_days,
        )
        log(AgentRole.DECISION, self.decision, "output", {
            "decision": decision.model_dump(),
            "basket": True,
            "legs": [p.symbol for p in legs],
        })
        quote = market.quotes.get(leg.symbol, {})
        risk = self.risk.check(
            decision,
            RiskContext(
                nav=portfolio.nav,
                positions=portfolio.positions,
                daily_pnl=portfolio.daily_pnl,
                drawdown=portfolio.drawdown,
                trades_today=portfolio.trades_today,
                market_open=market.market_open or "/" in leg.symbol,
                avg_volume=int(quote.get("avg_volume", 0)),
                last_price=float(quote.get("price", decision.price)),
                cash=portfolio.cash,
                crypto_cash=portfolio.crypto_cash,
            ),
        )
        log(AgentRole.RISK, self.risk, "output", {"risk": risk.model_dump()})
        if not risk.approved:
            if risk.halt_trading:
                self._set_flag(risk.halt_reason or "halt", "true")
                notify("trading_halt", f"{risk.halt_reason}: {' '.join(risk.reasons)}")
                return LoopResult(run_id=run_id, status="halted", trades_attempted=0, decision=decision,
                                  risk=risk, messages=messages, exits=exits)
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision,
                              risk=risk, messages=messages, exits=exits)

        if self._blocked_retry(decision):
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision,
                              risk=risk, messages=messages, exits=exits)
        fill = self.execution.execute(risk, price)
        log(AgentRole.EXECUTION, self.execution, "output", {"fill": fill.model_dump()})
        self._remember_attempt(decision, fill)
        if fill.status not in (OrderStatus.FILLED, OrderStatus.ACCEPTED):
            return LoopResult(run_id=run_id, status="rejected", trades_attempted=0, decision=decision,
                              risk=risk, fill=fill, messages=messages, exits=exits)
        self._record_trade(run_id, decision, risk, fill)
        self._save_plan(decision, fill)

        if live_book:
            portfolio = live_portfolio_or_default()
        summary = self.monitor.monitor(portfolio)
        log(AgentRole.MONITOR, self.monitor, "output", {"summary": summary.model_dump()})
        return LoopResult(
            run_id=run_id,
            status="executed" if fill.status == OrderStatus.FILLED else "submitted",
            trades_attempted=1,
            decision=decision,
            risk=risk,
            fill=fill,
            messages=messages,
            exits=exits,
        )

    @staticmethod
    def _save_plan(decision, fill) -> None:
        """Write the entry's exit contract so the manager can trail it later.

        A second buy of a name already held *adds to a position*; it does not open
        a new one. Overwriting the plan with the new fill would quietly redefine
        the contract: the entry would move to the last add's price, so a position
        scaled into over a rising market would report 0R when it is really +2R,
        and the stop the risk was sized against would be lost. The entry is
        therefore blended, the quantity summed, and the original stop and target
        kept — they are the terms the first trade was taken on, and only the
        manager's ratchet is allowed to tighten them.
        """
        try:
            from ..services import exit_plan

            entry = float(getattr(fill, "fill_price", 0.0) or decision.price)
            # Duck-typed decisions in tests and older callers predate the field;
            # an absent instrument is an equity, never a contract.
            instrument = getattr(decision, "instrument", "equity") or "equity"
            stop = decision.stop_loss
            target = decision.target
            if not (entry > 0 and stop and target):
                return
            # An accepted-but-unfilled order has no fill quantity to add yet.
            added = float(getattr(fill, "quantity", 0.0) or 0.0) or float(decision.quantity or 0.0)

            prior = exit_plan.load(decision.symbol)
            adding = (
                prior is not None
                and prior.quantity > 0
                and added > 0
                and prior.direction == (1 if decision.side == Side.BUY else -1)
            )
            if adding:
                total = prior.quantity + added
                blended = (prior.entry * prior.quantity + entry * added) / total
                peak = prior.peak if prior.peak is not None else entry
                peak = max(peak, entry) if prior.direction > 0 else min(peak, entry)
                plan = exit_plan.ExitPlan(
                    symbol=decision.symbol,
                    side=prior.side,
                    entry=round(blended, 4),
                    stop=prior.stop,
                    target=prior.target,
                    atr=prior.atr,
                    risk_per_unit=prior.risk_per_unit,
                    quantity=round(total, 8),
                    opened_at=prior.opened_at,
                    strategy_id=prior.strategy_id or decision.strategy_id,
                    max_hold_days=prior.max_hold_days,
                    partial_done=prior.partial_done,
                    peak=round(peak, 4),
                    news_score=decision.news_score,
                    history=list(prior.history),
                    instrument=prior.instrument,
                    expiry=prior.expiry,
                )
                exit_plan.record(
                    plan,
                    f"added {added:g} at {entry:g}; entry blended to {plan.entry:g}, position now {total:g}",
                )
                exit_plan.save(plan)
                return

            plan = exit_plan.ExitPlan(
                symbol=decision.symbol,
                side=decision.side.value,
                entry=entry,
                stop=stop,
                target=target,
                atr=decision.atr
                or (
                    # No bar history exists for an OCC symbol, so the option's
                    # own scale stands in for the daily range rather than asking
                    # the universe service for a ticker it has never heard of.
                    entry * exit_plan.OPTION_DAILY_MOVE
                    if instrument == "option"
                    else exit_plan.daily_move(decision.symbol, entry)
                ),
                risk_per_unit=decision.risk_per_unit or abs(entry - stop),
                quantity=decision.quantity,
                opened_at=datetime.now(timezone.utc).isoformat(),
                strategy_id=decision.strategy_id,
                max_hold_days=decision.max_hold_days,
                peak=entry,
                news_score=decision.news_score,
                # A contract's plan carries the two fields a share plan has no
                # use for: the instrument, so the manager reviews it as premium
                # rather than as a price, and the expiry, which is the deadline
                # the day count cannot express.
                instrument=instrument,
                expiry=getattr(getattr(decision, "option", None), "expiry", None),
            )
            exit_plan.record(plan, f"opened {decision.quantity:g} at {entry:g}")
            exit_plan.save(plan)
        except Exception:  # noqa: BLE001 — a plan is bookkeeping, never a trade blocker
            logger.warning("could not persist exit plan for %s", decision.symbol, exc_info=True)

    def _blocked_retry(self, decision) -> bool:
        """An identical retry of a broker rejection cannot fill this tick.

        Size is part of "identical": after the risk gate negotiates a smaller
        quantity (e.g. down to what crypto cash can cover) the retry is a new
        order and has to reach the broker.
        """
        last = self._last_rejection.get((decision.symbol, decision.side.value))
        if last is None:
            return False
        last_price, last_qty = last
        return (
            abs(decision.price - last_price) <= max(last_price * 0.005, 1e-9)
            and abs(decision.quantity - last_qty) <= max(abs(last_qty) * 0.01, 1e-12)
        )

    def _remember_attempt(self, decision, fill) -> None:
        """Track broker rejections and learn the real crypto cash available."""
        key = (decision.symbol, decision.side.value)
        if fill.status == OrderStatus.REJECTED:
            self._last_rejection[key] = (decision.price, decision.quantity)
            _learn_crypto_cash(decision.symbol, getattr(fill, "reason", None))
        else:
            self._last_rejection.pop(key, None)

    @staticmethod
    def _persist(msg: AgentMessage) -> None:
        try:
            from ..db import get_session
            from ..db.models import AgentMessage as Row

            session = get_session()
            session.add(Row(run_id=msg.run_id, ts=msg.ts, role=msg.role.value, agent_name=msg.agent_name, kind=msg.kind, payload_json=json.dumps(msg.payload)))
            session.commit()
            session.close()
        except Exception:  # noqa: BLE001 — audit persistence must never block the loop
            pass

    @staticmethod
    def _record_trade(run_id: str, decision, risk, fill) -> None:
        try:
            from ..db import get_session
            from ..db.models import Trade

            # Filled or accepted: both are live orders, and the row says which,
            # so the ledger no longer silently diverges from the broker. With no
            # fill price yet, the decision price is the best estimate available.
            fill_price = float(getattr(fill, "fill_price", 0.0) or 0.0)
            price = fill_price if fill_price > 0 else float(decision.price or 0.0)
            payload = decision.model_dump()
            payload["recorded_status"] = getattr(fill.status, "value", str(fill.status))
            payload["recorded_price"] = price
            session = get_session()
            session.add(
                Trade(
                    run_id=run_id,
                    ts=datetime.now(timezone.utc),
                    symbol=decision.symbol,
                    side=decision.side.value,
                    strategy=getattr(decision, "strategy_id", None),
                    quantity=risk.quantity,
                    price=price,
                    stop_loss=risk.stop_loss,
                    decision_json=json.dumps(payload),
                )
            )
            session.commit()
            session.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _set_flag(name: str, value: str) -> None:
        try:
            from ..db import get_session
            from ..db.models import SystemFlag

            session = get_session()
            flag = session.get(SystemFlag, name)
            if flag is None:
                session.add(SystemFlag(name=name, value=value, set_at=datetime.now(timezone.utc)))
            else:
                flag.value = value
                flag.set_at = datetime.now(timezone.utc)
            session.commit()
            session.close()
        except Exception:  # noqa: BLE001
            pass