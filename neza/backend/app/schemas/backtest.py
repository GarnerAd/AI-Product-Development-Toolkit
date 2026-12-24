"""Backtesting schemas (BTST screen contract)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class BacktestRequest(BaseModel):
    strategy: str = "momentum_12_1"
    params: dict = Field(default_factory=dict)
    # A symbol is never legitimately empty, and a very short window produces
    # metrics with no trades behind them (a 10-bar run "succeeded" with an
    # all-cash equity curve). Both are rejected rather than reported as results.
    symbol: str = Field(default="SPY", min_length=1)
    # The window the agent gate evaluates, so BTST predicts what the gate will
    # decide. Guarded by a test against universe._HISTORY.
    days: int = Field(default=750, ge=60)


class OptimizationRequest(BaseModel):
    strategy: str = "momentum_12_1"
    symbol: str = "SPY"
    days: int = 750


class BacktestMetrics(BaseModel):
    initial_capital: float
    final_equity: float
    cagr: float            # net annualized % (0.08 = 8%)
    sharpe: float          # excess over `risk_free`, annualized
    deflated_sharpe: float # probability: PSR vs the best Sharpe expected from luck
    psr: float             # probability Sharpe > 0, vs SR* = 0
    max_drawdown: float    # percent, negative
    alpha: float           # annualized %, CAPM/Jensen against `risk_free`
    beta: float
    volatility: float      # annualized %
    win_rate: float        # share of in-market DAYS that closed positive (not per trade)
    trades: int
    n_trials: int = 1      # configurations the deflated Sharpe is haircut across
    risk_free: float = 0.0 # annual rate used by sharpe/alpha (0.04 = 4%)
    benchmark_cagr: float


class SeriesPayload(BaseModel):
    dates: list[str]
    equity: list[float]
    benchmark: list[float]
    drawdown: list[float]


class BacktestResponse(BaseModel):
    strategy: str
    symbol: str
    basket: list[str] | None = None  # legs of a panel strategy, absent single-name
    source: str = "synthetic"    # "real" | "synthetic"
    params: dict
    config: dict
    metrics: BacktestMetrics
    series: SeriesPayload


class SweepRow(BaseModel):
    params: dict
    sharpe: float
    cagr: float
    max_drawdown: float


class OptimizationResponse(BaseModel):
    strategy: str
    symbol: str
    source: str = "synthetic"
    n_trials: int
    best_params: dict
    best_sharpe: float
    sweep: list[SweepRow]
    pbo: float                   # probability of backtest overfitting
    cpcv: list[float]            # OOS Sharpe per fold for the best config
    cpcv_mean: float
    cpcv_prob_positive: float
    deflated_sharpe: float


class StrategyInfo(BaseModel):
    id: str
    name: str
    description: str
    default_params: dict
    grid: dict[str, list[float]]
    asset_class: str = "equity"
    live: bool = True
    panel: bool = False
    symbol: str | None = None


class StrategyTrialOut(BaseModel):
    """One row of the trial ledger — a single gate verdict, never overwritten."""

    id: int
    ts: str | None
    strategy_id: str
    params: dict
    params_hash: str
    scope: str              # a symbol, or "basket:UNIVERSE" / "basket:CRYPTO"
    n_bars: int | None
    data_end: str | None    # ISO date of the last bar judged
    passed: bool
    sharpe: float | None
    deflated_sharpe: float | None
    dsr: float | None
    max_drawdown: float | None
    trades: int | None
    oos_sharpe: float | None
    source: str             # real | synthetic
    n_candidates: int | None
    origin: str             # nightly | sweep | manual
    reasons: list[str]


class VolSurfaceResponse(BaseModel):
    symbol: str
    source: str = "synthetic"
    atm_vol: float
    tenors_days: list[int]
    moneyness: list[float]
    surface: list[list[float]]