"""Agent message schemas.

These Pydantic models are the single contract for every inter-agent message in
the trading loop. Every object that flows between agents is one of these types,
so the SQLite audit trail records exactly what the platform reasoned about.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum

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