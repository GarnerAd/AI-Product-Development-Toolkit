"""Portfolio (PORT) schemas."""
from __future__ import annotations

from pydantic import BaseModel


class PortfolioSummary(BaseModel):
    nav: float
    day_pnl: float
    day_pnl_pct: float
    net_exposure: float       # dollars (signed)
    net_exposure_pct: float   # of NAV
    gross_exposure_pct: float
    cash: float
    risk_zone: str            # "green" | "amber" | "red"
    risk_zone_label: str


class SleeveAllocation(BaseModel):
    sleeve: str
    market_value: float
    weight: float             # of NAV


class AttributionItem(BaseModel):
    symbol: str
    sleeve: str
    allocation_bps: float
    selection_bps: float
    interaction_bps: float
    total_bps: float


class Greeks(BaseModel):
    delta: float
    gamma: float
    vega: float
    theta: float


class VaRMethod(BaseModel):
    method: str
    confidence: float
    horizon_days: int
    value_usd: float
    value_pct: float


class KupiecResult(BaseModel):
    confidence: float
    p_value: float
    breaches: int
    observations: int


class VaRPanel(BaseModel):
    nav: float
    methods: list[VaRMethod]
    kupiec: KupiecResult


class StressScenario(BaseModel):
    name: str
    description: str
    pnl: float
    pnl_pct: float


class PortfolioOverview(BaseModel):
    summary: PortfolioSummary
    sleeves: list[SleeveAllocation]
    attribution: list[AttributionItem]
    greeks: Greeks
    var: VaRPanel
    stress: list[StressScenario]


class TradePnlRow(BaseModel):
    """One closed trade: a sell fill matched FIFO against the lots it closed."""

    closed_at: str | None
    opened_at: str | None
    symbol: str
    quantity: float            # quantity sold
    matched_quantity: float    # quantity with a known cost lot
    entry_price: float | None  # FIFO-weighted average entry of the matched lots
    exit_price: float
    pnl: float | None          # realised profit/loss on the matched quantity
    pnl_pct: float | None      # of the matched cost basis
    holding_days: float | None
    order_id: str | None = None
    basis_missing: bool = False  # no cost lot in the replayed history


class OpenTradeRow(BaseModel):
    """A still-open position: unrealised, not yet a profit or a loss."""

    symbol: str
    quantity: float
    entry_price: float
    last_price: float
    market_value: float
    unrealized: float
    unrealized_pct: float
    opened_at: str | None = None


class TradePnlSummary(BaseModel):
    realized_profit: float   # sum of winning closed trades
    realized_loss: float     # sum of losing closed trades (negative)
    realized_total: float
    closed_count: int        # closed trades with a known cost basis
    unmatched_count: int = 0
    winners: int
    losers: int
    win_rate: float | None
    avg_win: float | None
    avg_loss: float | None
    profit_factor: float | None
    unrealized_total: float
    best_symbol: str | None = None
    best_pnl: float | None = None
    worst_symbol: str | None = None
    worst_pnl: float | None = None


class TradePnlResult(BaseModel):
    """Per-trade profit and loss for the PORT screen."""

    key: str
    source: str             # "broker" | "manual"
    as_of: str
    empty: bool = False
    note: str | None = None
    error: str | None = None
    fills_used: int = 0
    summary: TradePnlSummary
    closed: list[TradePnlRow]
    open: list[OpenTradeRow]