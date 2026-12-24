"""Market data schemas used by the MKTS screen and the live ticker stream."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel


class Timeframe(str, Enum):
    D1 = "1D"
    W1 = "1W"
    M1 = "1M"
    YTD = "YTD"
    Y1 = "1Y"


class TickerChip(BaseModel):
    symbol: str
    name: str
    price: float
    change_pct: float
    # Unix timestamp of the quote this chip was built from. Lets the UI show how
    # old a price is instead of implying everything on the tape is live.
    as_of: float | None = None


class NewsItem(BaseModel):
    headline: str
    source: str
    ts: float
    link: str | None = None
    polarity: float | None = None


class SessionState(BaseModel):
    market: str   # NY | LDN | TYO
    label: str
    is_open: bool


class SessionCountdown(BaseModel):
    """Status-bar market clock: "5h56 left" (open) or "in 12h41" (closed)."""

    market: str   # NY | LDN | NSE | TYO
    label: str
    is_open: bool
    text: str     # "5h56 left" | "in 12h41" | "—"


class RegionTile(BaseModel):
    region: str
    name: str
    instrument: str
    change_pct: float


class PulseComponents(BaseModel):
    """Point contributions behind the daily pulse score (score ~= 50 + terms)."""

    equity: float      # ±25 — S&P 500 daily move, ±1% saturates
    volatility: float  # ±25 — VIX daily change, a 3-point spike saturates
    yields: float      # ±10 — 10-year yield daily change, ±10bp saturates


class MarketPulse(BaseModel):
    score: float            # 0-100, higher = risk-on (one day)
    regime: str             # Risk-On | Neutral | Risk-Off
    sparkline: list[float]  # trailing daily risk scores
    # Mean of the last five daily scores: the same data, less sensitive to a
    # single session's VIX print.
    score_5d: float | None = None
    regime_5d: str | None = None
    # Why the score is what it is: the three input terms above, in points.
    components: PulseComponents | None = None


class IndexQuote(BaseModel):
    symbol: str
    name: str
    value: float
    change: float
    unit: str  # "pct" | "bps"


class FxQuote(BaseModel):
    pair: str
    symbol: str
    rate: float
    change_pct: float


class CommodityQuote(BaseModel):
    symbol: str
    name: str
    price: float
    change_pct: float


class CryptoQuote(BaseModel):
    symbol: str
    name: str
    price: float
    change_pct: float


class MacroSeries(BaseModel):
    series_id: str
    name: str
    value: float | None = None
    unit: str
    change_pct: float | None = None  # YoY % where applicable (e.g. CPI)
    # Change from the prior observation, in the series' own units (pp for a
    # rate, thousands for payrolls). None when the provider carried the value
    # forward, i.e. no new print.
    change_abs: float | None = None
    as_of: str | None = None
    available: bool = False          # False when FRED key missing / request failed


class YieldPoint(BaseModel):
    tenor: str
    yield_pct: float
    # None when the series carries the previous value forward (weekend/holiday):
    # that is "no new print", not a flat session.
    change_bps: float | None = None
    source: str | None = None   # "fred" | "yfinance" | "cached"
    as_of: str | None = None    # observation date


class MarketOverview(BaseModel):
    timeframe: Timeframe
    as_of: str
    source: str  # "live" | "fallback"
    heatmap: list[RegionTile]
    pulse: MarketPulse
    indices: list[IndexQuote]
    fx: list[FxQuote]
    commodities: list[CommodityQuote]
    crypto: list[CryptoQuote]
class Rating(BaseModel):
    """One agency's sovereign credit rating."""

    agency: str          # "S&P" | "Moody's" | "Fitch"
    grade: str | None    # e.g. "AA+", "Aaa", "BBB-"; None when unavailable


class SovereignRow(BaseModel):
    """One row in the sovereigns list view."""

    country: str
    iso3: str
    sp: str | None
    moodys: str | None
    fitch: str | None
    yield_10y: float | None
    yield_2y: float | None
    policy_rate: float | None
    real_rate: float | None          # 10Y minus latest CPI (%, approximate)
    spread_vs_us_bp: float | None
    spread_vs_de_bp: float | None
    cds_bp: float | None
    is_investment_grade: bool
    curve_inverted: bool             # 10Y - 2Y < 0
    updated_at: str | None
    stale: bool = False              # True when field is carried/missing


class SovereignListSummary(BaseModel):
    count: int
    median_10y: float | None
    median_policy: float | None
    highest_10y: tuple[str, float] | None     # (country, yield %)
    lowest_10y: tuple[str, float] | None
    inverted_count: int
    ig_count: int
    hy_count: int
    widest_cds: tuple[str, float] | None       # (country, CDS bps)
    updated_at: str | None


class SovereignList(BaseModel):
    summary: SovereignListSummary
    rows: list[SovereignRow]


class MaturityRow(BaseModel):
    tenor: str
    yield_pct: float | None
    change_1m_bps: float | None
    change_6m_bps: float | None
    change_12m_bps: float | None
    as_of: str | None


class CurveSnapshot(BaseModel):
    label: str                       # "Now" | "1M ago" | "6M ago" | "12M ago"
    points: list[YieldPoint]


class SovereignDetail(BaseModel):
    country: str
    iso3: str
    ratings: list[Rating]
    is_investment_grade: bool
    yield_10y: float | None
    yield_rank: int | None           # 1 = highest 10Y among listed sovereigns
    policy_rate: float | None
    real_rate: float | None
    curve_10y2y_bps: float | None
    cds_bp: float | None
    changes_bp: dict[str, float | None]   # 1W / 1M / 3M / 6M / YTD / 1Y
    high_low_note: str
    history: list[YieldPoint]        # 10Y daily history (mock for now)
    maturities: list[MaturityRow]
    curve_snapshots: list[CurveSnapshot]
    updated_at: str | None
    stale: bool = False