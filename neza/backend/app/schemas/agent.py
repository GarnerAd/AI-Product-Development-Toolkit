"""Agent message schemas.

These Pydantic models are the single contract for every inter-agent message in
the trading loop. Every object that flows between agents is one of these types,
so the SQLite audit trail records exactly what the platform reasoned about.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


def new_id(prefix: str = "msg") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class AgentRole(str, Enum):
    ANALYST = "analyst"
    STRATEGY = "strategy"
    DECISION = "decision"
    RISK = "risk"
    EXECUTION = "execution"
    MONITOR = "monitor"
    # Owns positions that are already open: breakeven, partial profits, trails,
    # time stops. Distinct from MONITOR, which only reconciles the book.
    MANAGER = "manager"


# --- market analyst ---------------------------------------------------------

class WatchCandidate(BaseModel):
    symbol: str
    sector: str
    reason: str
    score: float


class AnalystReport(BaseModel):
    regime: str
    risk_on: float          # 0..1
    trending: float         # 0..1
    vol_level: str
    sector_strength: dict[str, float]
    watchlist: list[WatchCandidate]
    rationale: str
    # Phase 16 additions — the analyst's cross-asset context. Defaulted so older
    # constructors keep working; the live agent fills these from the sovereign,
    # macro, and equity-research providers.
    sovereign_inversions: list[str] = Field(default_factory=list)   # countries with 10Y < 2Y
    macro_signals: dict[str, float] = Field(default_factory=dict)   # indicator -> latest value
    equity_scorecards: dict[str, str] = Field(default_factory=dict) # symbol -> "strong"/"fair"/"weak"
    # Per-symbol news read, -1..+1, scored from the same headline batch the
    # prose summary uses. DecisionAgent vetoes a buy into bad news and boosts a
    # name with a favourable one; before this existed the news only decorated
    # the rationale string and could never change a trade.
    news_scores: dict[str, float] = Field(default_factory=dict)
    # symbol -> event label ("earnings", "legal", "halt"); an event risk means
    # the position can gap through its stop, so fresh entries are refused.
    news_flags: dict[str, str] = Field(default_factory=dict)
    # The headlines the scores were built from, so an operator can audit why a
    # name was vetoed rather than taking the score on trust.
    headlines: list[str] = Field(default_factory=list)


# --- strategy ---------------------------------------------------------------

class StrategyProposal(BaseModel):
    strategy_id: str
    symbol: str
    sector: str
    side: Side
    entry_rule: str
    exit_rule: str
    params: dict
    expected_holding_days: int
    confidence: float
    backtest_passed: bool = True
    rationale: str
    # Fraction of the strategy's normal position size to take. A vol-targeted
    # rule that says "half a bet today" says it here rather than pretending
    # its signal is binary; clamped to [0, 1] by the sizing path.
    target_weight: float = 1.0
    # How the idea may be expressed. A strategy proposes a *name*, not a
    # contract; when options are armed the decision agent may express a long
    # idea in calls, and `option_right` is the strategy's own preference when
    # it has one. Both are defaulted so every existing strategy is unchanged.
    instrument: Literal["equity", "crypto", "option"] = "equity"
    option_right: str | None = None


# --- options ----------------------------------------------------------------

# One listed option contract covers 100 shares. There are two units and the
# whole option path is an exercise in never confusing them:
#
# * **dollars per contract** (premium × 100) — everything an agent decides with.
#   OptionSpec.cost, TradeDecision.price/stop_loss/target, RiskDecision.option
#   .cost, Fill.fill_price, an option ExitPlan's entry/stop/target/atr/
#   risk_per_unit, ExitAction.price/stop, and every Trade row for a contract.
#   A debit, a stop and a P&L are all quoted this way, so 1 position of 2
#   contracts at 5.30 is "2 at 530" and is 1060 real dollars.
# * **per-share premium** — what a venue quotes and what a broker position says.
#   OptionSpec.mid (the limit price an order is sent at), Order.limit_price for
#   a contract, Alpaca's order payload, BrokerPosition.avg_entry_price, and the
#   book's PositionView.price.
#
# The conversion therefore happens at the venue boundary and nowhere else:
# brokers/alpaca.py on the way out (_price_str) and on the way back in
# (filled_avg_price × 100), brokers/paper.py for cash and fills, and
# broker_book._build_snapshot when it turns a position into a view. A new
# consumer that reads a price has to say which of the two it is holding — that
# is the only place a 100× error can come from.
CONTRACT_MULTIPLIER = 100.0

# An OCC symbol: root, YYMMDD, C|P, and the strike in thousandths over 8 digits
# (``00550000`` → 550.0). The pattern lives here because the broker, the market
# data layer, the book and the agents all have to agree on what an option
# symbol looks like — a disagreement is a 100× error in a P&L, not a cosmetic one.
OCC_RE = re.compile(r"^([A-Z]{1,5})(\d{6})([CP])(\d{8})$")


def is_option_symbol(symbol: str | None) -> bool:
    """True for an OCC option symbol, e.g. ``SPY261223C00550000``."""
    return bool(OCC_RE.match((symbol or "").strip().upper()))


def option_underlying(symbol: str | None) -> str | None:
    """The root of an OCC symbol (``AAPL`` for ``AAPL250620C00200000``).

    None for anything that is not an option symbol, so callers can use this as
    the test as well: a None answer means "treat it as an ordinary symbol".
    """
    match = OCC_RE.match((symbol or "").strip().upper())
    return match.group(1) if match else None


def position_notional(symbol: str | None, quantity: float, price: float) -> float:
    """Dollars of exposure for a position quoted at a *per-share* price.

    Every exposure check in the platform (gross, sector, single-name, premium)
    asks the same question — how many dollars does this position tie up — and
    the answer is `quantity × price` for shares and crypto but `× 100` for a
    contract, because its price is a per-share premium while its quantity is
    contracts. Doing that multiplication inline is how an option position ends
    up looking a hundred times smaller than it is.
    """
    notional = abs(float(quantity or 0.0) * float(price or 0.0))
    return notional * CONTRACT_MULTIPLIER if is_option_symbol(symbol) else notional


# Default option limits. The contract selector, the sizing plan and the risk
# gate all read these, so the three can never disagree about what "a normal
# option trade" is. `RiskLimits` re-exposes each as a field, so a deployment
# can tighten one without editing the code.
DEFAULT_OPTION_PREMIUM_PCT = 0.02      # debit at risk per idea, fraction of NAV
DEFAULT_OPTIONS_EXPOSURE_PCT = 0.10    # total premium the book may carry
DEFAULT_OPTION_DTE_MIN = 7
DEFAULT_OPTION_DTE_MAX = 45
DEFAULT_OPTION_SPREAD_PCT = 0.15       # widest bid/ask spread worth crossing
DEFAULT_OPTION_MIN_OPEN_INTEREST = 100
DEFAULT_OPTION_MAX_CONTRACTS = 5


class OptionSpec(BaseModel):
    """The listed contract a decision is about.

    The strategy layer never picks a strike — a deterministic selector does —
    so the decision carries the whole selection: what was chosen, what it cost,
    and how the delta was arrived at. A vendor greek and a modelled one are not
    the same evidence, and the audit trail has to say which was used.
    """

    underlying: str
    contract: str              # OCC symbol, e.g. "AAPL250620C00200000"
    expiry: str                # ISO date
    right: str                 # "call" | "put"
    strike: float
    mid: float                 # per-share premium the limit is placed at
    cost: float                # dollars for one contract (mid × 100) — this is 1R
    delta: float               # signed: puts are negative
    delta_source: str = "vendor"   # "vendor" | "model"
    spread_pct: float = 0.0        # (ask − bid) / mid, at selection
    open_interest: int = 0
    dte: int = 0                   # calendar days to expiry, at selection


# --- decision ---------------------------------------------------------------

class TradeDecision(BaseModel):
    symbol: str
    sector: str
    strategy_id: str | None = None
    side: Side
    quantity: float
    price: float
    stop_loss: float | None = None
    target: float | None = None
    confidence: float
    rationale: str
    # Volatility context the stop/target were derived from. Carried through to
    # Risk so the position manager can trail the stop by the same unit the
    # entry was risked in — a 2.5R target means nothing without the R.
    atr: float | None = None
    risk_per_unit: float | None = None
    max_hold_days: int = 30
    # The news read that shaped this decision (-1..+1), so the audit trail shows
    # whether the trade was taken into a headwind and survived the veto.
    news_score: float | None = None
    # What is actually being bought. "option" means `symbol` is an OCC contract,
    # `price` is the dollar cost of one contract, and `option` carries the rest
    # of the selection. Defaulted, because every existing decision is an equity.
    instrument: Literal["equity", "crypto", "option"] = "equity"
    option: OptionSpec | None = None


# --- risk -------------------------------------------------------------------

# PORT limits, the single source of truth shared by the portfolio screen and the
# deterministic RiskAgent. The screen *reports* breaches against these caps and
# the RiskAgent *enforces* them at order time, so they must not drift apart.
SINGLE_NAME_CAP = 0.25   # max weight of one name in NAV
SECTOR_CAP = 0.40        # max weight of one sector in NAV


class Position(BaseModel):
    symbol: str
    sector: str
    quantity: float   # signed: negative = short; fractional is real
    price: float


class RiskLimits(BaseModel):
    max_position_pct: float = SINGLE_NAME_CAP
    max_sector_exposure_pct: float = SECTOR_CAP
    max_total_exposure_pct: float = 1.20
    max_daily_loss_pct: float = 0.03     # kill-switch for the day
    max_drawdown_pct: float = 0.15       # halt until manual reset
    max_trades_per_day: int = 20
    min_avg_volume: int = 500_000
    min_price: float = 5.0
    # The share bar is calibrated on a $5 stock (500k × $5 = $2.5M a day).
    # Share counts alone are not comparable across prices: the FX proxies the
    # loop now trades (FXE: ~68k shares at ~$99) turn over $6.7M a day and
    # would be refused by a screen that only counts shares, so a name clears
    # the liquidity screen on either measure.
    min_dollar_volume: float = 2_500_000.0
    # Smallest order Alpaca will accept: its crypto endpoint answers anything
    # under $10 with 403 "cost basis must be >= minimal amount of order 10".
    # A risk agent that "approves" a smaller order approves a rejection.
    min_notional: float = 10.0
    require_stop_loss: bool = True
    # --- options ------------------------------------------------------------
    # On, and the deployment's OPTIONS_ENABLED switch has to agree: the gate
    # still refuses every option idea when either side is off, so switching
    # options off is one line in either place and never a code change.
    options_enabled: bool = True
    # Premium at risk on one option idea, as a fraction of NAV. A long option
    # can lose the whole debit, so this is the loss the trade is sized to —
    # there is no stop distance to divide by.
    max_option_premium_pct: float = DEFAULT_OPTION_PREMIUM_PCT
    # Total option premium the book may hold at once.
    max_options_exposure_pct: float = DEFAULT_OPTIONS_EXPOSURE_PCT
    # Expiry window. Inside a week theta is a countdown, past six weeks the
    # contract is dear and slow; the window is where a swing idea lives.
    min_option_dte: int = DEFAULT_OPTION_DTE_MIN
    max_option_dte: int = DEFAULT_OPTION_DTE_MAX
    # A spread wider than this makes the round trip cost more than the edge.
    max_option_spread_pct: float = DEFAULT_OPTION_SPREAD_PCT
    # Open interest is the only way out that is not the market maker's bid.
    min_option_open_interest: int = DEFAULT_OPTION_MIN_OPEN_INTEREST
    # Contracts per idea, whatever the premium cap would allow.
    max_option_contracts: int = DEFAULT_OPTION_MAX_CONTRACTS


class RiskContext(BaseModel):
    nav: float
    positions: list[Position] = Field(default_factory=list)
    daily_pnl: float = 0.0
    drawdown: float = 0.0        # negative fraction
    trades_today: int = 0
    market_open: bool = True
    avg_volume: int = 0          # shares, for the traded symbol
    last_price: float = 0.0
    cash: float | None = None    # settled cash; None = unknown, skip the screen
    crypto_cash: float | None = None  # crypto-USD pool when smaller than cash


class RiskDecision(BaseModel):
    approved: bool
    reasons: list[str] = Field(default_factory=list)
    symbol: str
    side: Side
    quantity: float
    stop_loss: float | None = None
    # Passed straight through from the decision: the exit leg the broker has to
    # rest, and the volatility unit the manager trails by. Risk does not invent
    # either — it only refuses a decision that lacks them.
    target: float | None = None
    atr: float | None = None
    risk_per_unit: float | None = None
    # The instrument travels with the approval: execution has to know it is
    # sending an OCC symbol as a limit-in-premium single-leg order rather than
    # a share order with bracket legs. Passed through, never invented here.
    instrument: Literal["equity", "crypto", "option"] = "equity"
    option: OptionSpec | None = None
    halt_trading: bool = False
    halt_reason: str | None = None
    details: dict = Field(default_factory=dict)


class ExitAction(BaseModel):
    """One thing the position manager did (or tried to do) to an open position."""

    symbol: str
    action: str                 # "breakeven" | "partial" | "trail" | "target" | "stop_out" | "news_exit" | "time_stop" | "protect"
    quantity: float = 0.0       # shares/coins sold, 0 for a stop move
    price: float | None = None  # price the action was taken at
    stop: float | None = None   # new resting stop, when the action moved it
    reason: str = ""
    r_multiple: float | None = None



# --- execution --------------------------------------------------------------

class OrderStatus(str, Enum):
    FILLED = "filled"
    PARTIAL = "partial"
    REJECTED = "rejected"
    ACCEPTED = "accepted"   # live at the broker, not yet filled (e.g. market closed)


class Order(BaseModel):
    order_id: str = Field(default_factory=lambda: new_id("ord"))
    symbol: str
    side: Side
    # Fractional quantities are real: a manual ticket must be able to sell the
    # 0.25167 AMD it holds, and Alpaca accepts fractional orders.
    quantity: float
    order_type: str = "market"          # "market" | "limit"
    limit_price: float | None = None
    time_in_force: str = "day"          # "day" | "gtc" (crypto needs gtc)
    stop_loss: float | None = None
    # The profit leg. Equities get it as the second leg of a bracket; crypto
    # venues accept only simple orders, so it is placed separately after the
    # fill. Without it a winner has no exit and round-trips into the stop.
    take_profit: float | None = None
    reference_price: float | None = None  # used by the paper broker for fill pricing


class Fill(BaseModel):
    order_id: str
    symbol: str
    side: Side
    quantity: float
    fill_price: float
    slippage_bps: float
    status: OrderStatus
    reason: str | None = None   # broker explanation when not filled


# --- monitor ----------------------------------------------------------------

class MonitorSummary(BaseModel):
    nav: float
    positions: int
    open_orders: int
    drift: float
    note: str


# --- shared inputs ----------------------------------------------------------

class PortfolioSnapshot(BaseModel):
    nav: float
    positions: list[Position] = Field(default_factory=list)
    daily_pnl: float = 0.0
    drawdown: float = 0.0
    trades_today: int = 0
    # Settled cash, when the book knows it: the risk gate sizes buys against
    # it so an order the broker would refuse is never sent.
    cash: float | None = None
    # The crypto-USD pool Alpaca actually lets an order spend (open crypto
    # orders hold part of it); learned from a 403 "available" figure.
    crypto_cash: float | None = None


class MarketSnapshot(BaseModel):
    market_open: bool = True
    # symbol -> {"price": float, "avg_volume": int}
    quotes: dict[str, dict] = Field(default_factory=dict)


# --- audit envelope + loop result -------------------------------------------

class AgentMessage(BaseModel):
    id: str = Field(default_factory=lambda: new_id("msg"))
    run_id: str
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    role: AgentRole
    agent_name: str
    kind: str          # "input" | "output"
    payload: dict


class LoopResult(BaseModel):
    run_id: str
    status: str        # "executed" | "submitted" | "rejected" | "halted"
    trades_attempted: int
    decision: TradeDecision | None = None
    risk: RiskDecision | None = None
    fill: Fill | None = None
    messages: list[AgentMessage] = Field(default_factory=list)
    # What the position manager did to positions that were already open, before
    # this loop considered any new entry.
    exits: list[ExitAction] = Field(default_factory=list)