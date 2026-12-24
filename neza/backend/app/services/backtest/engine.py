"""Vectorized backtest engine with realistic slippage + commission models.

The engine is deterministic and lookahead-safe: a strategy's signal at day t
becomes the position held during day t+1 (signals are shifted by one bar), and
rebalancing costs scale with turnover.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ...config import get_settings


@dataclass
class BacktestConfig:
    initial_capital: float = 100_000.0
    slippage_bps: float = 5.0     # price impact per unit traded
    commission_bps: float = 2.0   # broker fee per unit of notional traded

    @classmethod
    def for_symbol(cls, symbol: str) -> "BacktestConfig":
        """Venue-accurate costs: Alpaca charges no equity commission; crypto's
        cost is the spread, which is several times wider than an equity's."""
        settings = get_settings()
        if "/" in symbol:
            return cls(slippage_bps=float(settings.backtest_crypto_cost_bps), commission_bps=0.0)
        return cls(slippage_bps=float(settings.backtest_equity_cost_bps), commission_bps=0.0)


@dataclass
class BacktestRun:
    dates: pd.DatetimeIndex
    equity: pd.Series
    benchmark: pd.Series
    drawdown: pd.Series
    returns: pd.Series        # daily net returns
    positions: pd.Series      # position held during each day
    trade_count: int | None = None  # explicit count for panel runs

    @property
    def trades(self) -> int:
        if self.trade_count is not None:
            return self.trade_count
        pos = self.positions.fillna(0.0)
        return int(((pos - pos.shift(1).fillna(0.0)).abs() > 0).sum())


class BacktestEngine:
    def __init__(self, config: BacktestConfig | None = None) -> None:
        self.config = config or BacktestConfig()

    def run(
        self,
        close: pd.Series,
        signals: pd.Series,
        benchmark: pd.Series | None = None,
    ) -> BacktestRun:
        cfg = self.config
        close = pd.Series(close, dtype=float)
        signals = pd.Series(signals, dtype=float).reindex(close.index).fillna(0.0).clip(-1.0, 1.0)

        asset_ret = close.pct_change().fillna(0.0)
        positions = signals.shift(1).fillna(0.0)
        turnover = (positions - positions.shift(1).fillna(0.0)).abs()
        cost = turnover * (cfg.slippage_bps + cfg.commission_bps) / 1e4
        net = positions * asset_ret - cost
        equity = cfg.initial_capital * (1.0 + net).cumprod()

        if benchmark is None:
            bench = close
        else:
            bench = pd.Series(benchmark, dtype=float).reindex(close.index).ffill()
        bench_ret = bench.pct_change().fillna(0.0)
        bench_equity = cfg.initial_capital * (1.0 + bench_ret).cumprod()

        drawdown = equity / equity.cummax() - 1.0

        return BacktestRun(
            dates=close.index,
            equity=equity,
            benchmark=bench_equity,
            drawdown=drawdown,
            returns=net,
            positions=positions,
        )

    def run_panel(
        self,
        closes: dict[str, pd.Series],
        weights: pd.DataFrame,
        benchmark: pd.Series | None = None,
    ) -> BacktestRun:
        """Portfolio backtest over several symbols.

        `weights` holds the target weight per symbol set at each day's close
        (sparse is fine — a missing date carries the previous target forward).
        The same one-bar shift as `run` applies, so a weight decided at t is
        held during t+1. Turnover costs are charged per unit of notional traded
        across all legs.
        """
        if not closes:
            raise ValueError("run_panel needs at least one symbol")
        cfg = self.config

        frame = pd.DataFrame({s: pd.Series(c, dtype=float) for s, c in closes.items()})
        frame = frame.sort_index().ffill()
        asset_ret = frame.pct_change().fillna(0.0)

        cols = [c for c in weights.columns if c in frame.columns]
        if not cols:
            raise ValueError("weights and closes share no symbols")
        targets = (
            weights[cols]
            .reindex(frame.index)
            .ffill()
            .fillna(0.0)
            .clip(-1.0, 1.0)
        )
        held = targets.shift(1).fillna(0.0)

        gross_ret = (held * asset_ret[cols]).sum(axis=1)
        delta = (held - held.shift(1).fillna(0.0)).abs()
        cost = delta.sum(axis=1) * (cfg.slippage_bps + cfg.commission_bps) / 1e4
        net = gross_ret - cost
        equity = cfg.initial_capital * (1.0 + net).cumprod()

        if benchmark is None:
            bench = frame.mean(axis=1)
        else:
            bench = pd.Series(benchmark, dtype=float).reindex(frame.index).ffill().bfill()
        bench_equity = cfg.initial_capital * (1.0 + bench.pct_change().fillna(0.0)).cumprod()

        drawdown = equity / equity.cummax() - 1.0
        # A trade is one leg changing size on one day — a 3-name rebalance is
        # three trades, not one portfolio-level turnover event.
        trade_count = int((delta > 1e-9).sum().sum())

        return BacktestRun(
            dates=frame.index,
            equity=equity,
            benchmark=bench_equity,
            drawdown=drawdown,
            returns=net,
            positions=held.abs().sum(axis=1),
            trade_count=trade_count,
        )