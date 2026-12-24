"""Backtest service: glue the engine, strategies, metrics, and validation.

Price data comes from real Alpaca daily bars when they are available and from
the deterministic synthetic generator otherwise, so a run is always
reproducible offline while normally reflecting the actual market. Every
response reports which of the two it used.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ...config import get_settings
from .. import universe
from ..market_data.bars import frame_for, real_bars_enabled
from . import strategies
from .engine import BacktestConfig, BacktestEngine
from .metrics import cagr, compute_metrics, deflated_sharpe_of, max_drawdown, sharpe_of
from .synthetic import generate_benchmark, generate_ohlcv
from .validation import cpcv, pbo

# (symbol, days) -> (ohlcv DataFrame, benchmark Series, source)
_DATA_CACHE: dict[tuple[str, int], tuple] = {}

# Crypto needs a crypto benchmark: comparing a 24/7 pair against SPY measures
# the weekend gap more than the strategy.
_CRYPTO_BENCHMARK = "BTC/USD"

# The two panels a multi-symbol strategy can trade. A panel strategy ignores the
# single-symbol request and runs on the whole basket.
BASKETS: dict[str, list[str]] = {
    "UNIVERSE": [symbol for symbol, _ in universe.UNIVERSE],
    "CRYPTO": [symbol for symbol, _ in universe.CRYPTO_UNIVERSE],
}


def _benchmark(symbol: str, frame: pd.DataFrame) -> pd.Series:
    """Real benchmark aligned to the traded series, else the synthetic index."""
    bench_symbol = _CRYPTO_BENCHMARK if "/" in symbol else "SPY"
    bench_frame = frame_for(bench_symbol)
    if bench_frame is not None:
        aligned = bench_frame["close"].reindex(frame.index).ffill().bfill()
        if aligned.notna().all():
            return aligned
    return generate_benchmark(n=len(frame))


def _data(symbol: str, days: int):
    days = max(252, min(int(days), 2000))
    key = (symbol, days)
    if key not in _DATA_CACHE:
        frame = frame_for(symbol) if real_bars_enabled() else None
        if frame is not None and len(frame) >= 252:
            frame = frame.tail(days)
            _DATA_CACHE[key] = (frame, _benchmark(symbol, frame), "real")
        else:
            _DATA_CACHE[key] = (
                generate_ohlcv(symbol, n=days),
                generate_benchmark(n=days),
                "synthetic",
            )
    return _DATA_CACHE[key]


def _basket_symbols(symbol: str) -> tuple[str, list[str]]:
    """Map a requested symbol to a tradable basket.

    Panel strategies trade a set of names, not one symbol. The screen sends the
    basket name ("UNIVERSE" / "CRYPTO"); a single ticker is read as a hint about
    which basket the caller meant (a crypto pair → the crypto basket).
    """
    if symbol in BASKETS:
        return symbol, list(BASKETS[symbol])
    key = "CRYPTO" if "/" in symbol else "UNIVERSE"
    return key, list(BASKETS[key])


def _panel_data(basket: str, days: int):
    """Aligned close panels + benchmark for a basket, real bars when available."""
    days = max(252, min(int(days), 2000))
    symbols = list(BASKETS[basket])
    closes: dict[str, pd.Series] = {}
    for symbol in symbols:
        series = universe.real_close_series(symbol)
        if series is not None and len(series) >= 252:
            closes[symbol] = series.tail(days)
    if len(closes) >= 2:
        bench_symbol = _CRYPTO_BENCHMARK if basket == "CRYPTO" else "SPY"
        bench = universe.real_close_series(bench_symbol)
        benchmark = bench if bench is not None else generate_benchmark(n=days)
        return closes, benchmark, "real"

    closes = {symbol: generate_ohlcv(symbol, n=days)["close"] for symbol in symbols}
    benchmark = generate_benchmark(n=days)
    return closes, benchmark, "synthetic"


def _grid_size(strategy_id: str) -> int:
    spec = strategies.get_strategy(strategy_id)
    n = 1
    for values in spec["grid"].values():
        n *= len(values)
    return max(n, 1)


def run_backtest(strategy_id: str, params: dict, symbol: str, days: int) -> dict:
    spec = strategies.get_strategy(strategy_id)
    if spec.get("panel"):
        return _run_panel_backtest(spec, strategy_id, params, symbol, days)
    ohlcv, benchmark, source = _data(symbol, days)
    close = ohlcv["close"]

    merged_params = {**spec["default_params"], **params}
    signal = spec["func"](close, merged_params)

    # Bar index of the first entry signal. Named for what it is — the first bar
    # the strategy could act on — rather than "warm-up", which would conflate
    # the lookback consuming the sample with the signal simply not triggering.
    # A 252-bar lookback on a 504-bar window means half the sample cannot trade,
    # so "1 trade" describes the window, not a considered decision.
    nonzero = np.flatnonzero(signal.values != 0)
    first_signal_bar = int(nonzero[0]) if nonzero.size else len(signal)
    tradable_bars = len(signal) - first_signal_bar

    engine = BacktestEngine()
    run = engine.run(close, signal, benchmark)

    in_market = run.positions != 0
    if in_market.any():
        win_rate = float((run.returns[in_market] > 0).mean())
    else:
        win_rate = 0.0

    bench_returns = benchmark.pct_change().fillna(0.0).values
    risk_free = float(get_settings().backtest_risk_free_rate)
    metrics = compute_metrics(
        run.returns.values,
        bench_returns,
        run.equity.values,
        run.benchmark.values,
        engine.config.initial_capital,
        run.trades,
        win_rate,
        _grid_size(strategy_id),
        risk_free,
    )

    return {
        "strategy": strategy_id,
        "symbol": symbol,
        "source": source,
        "params": merged_params,
        "config": {
            "initial_capital": engine.config.initial_capital,
            "slippage_bps": engine.config.slippage_bps,
            "commission_bps": engine.config.commission_bps,
            "first_signal_bar": first_signal_bar,
            "tradable_bars": tradable_bars,
        },
        "metrics": metrics,
        "series": {
            "dates": [d.strftime("%Y-%m-%d") for d in run.dates],
            "equity": [round(float(x), 2) for x in run.equity],
            "benchmark": [round(float(x), 2) for x in run.benchmark],
            "drawdown": [round(float(x), 4) for x in run.drawdown],
        },
    }


def run_optimization(strategy_id: str, symbol: str, days: int) -> dict:
    spec = strategies.get_strategy(strategy_id)
    if spec.get("panel"):
        return _run_panel_optimization(spec, strategy_id, symbol, days)
    ohlcv, benchmark, source = _data(symbol, days)
    close = ohlcv["close"]

    _, combos = strategies.expand_grid(spec["grid"])
    n_trials = len(combos)
    engine = BacktestEngine()
    risk_free = float(get_settings().backtest_risk_free_rate)

    returns_matrix = np.zeros((n_trials, len(close)))
    sweep: list[dict] = []
    for i, params in enumerate(combos):
        run = engine.run(close, spec["func"](close, params), benchmark)
        returns_matrix[i] = run.returns.values
        sweep.append(
            {
                "params": params,
                "sharpe": round(sharpe_of(run.returns.values, risk_free), 3),
                "cagr": round(cagr(engine.config.initial_capital, float(run.equity.iloc[-1]), len(close)), 4),
                "max_drawdown": round(max_drawdown(run.equity.values), 4),
            }
        )

    best_index = int(np.argmax([row["sharpe"] for row in sweep]))
    best_sharpe = sweep[best_index]["sharpe"]
    best_returns = returns_matrix[best_index]

    # One estimator, shared with the report and the gate: the probability that
    # the best config's Sharpe clears the luck bar for n_trials.
    dsr = deflated_sharpe_of(best_returns, n_trials, risk_free)["probability"]
    oos = cpcv(best_returns)

    return {
        "strategy": strategy_id,
        "symbol": symbol,
        "source": source,
        "n_trials": n_trials,
        "best_params": combos[best_index],
        "best_sharpe": best_sharpe,
        "sweep": sweep,
        "pbo": round(pbo(returns_matrix), 3),
        "cpcv": oos,
        "cpcv_mean": round(float(np.mean(oos)), 3) if oos else 0.0,
        "cpcv_prob_positive": round(float(np.mean([s > 0 for s in oos])), 3) if oos else 0.0,
        "deflated_sharpe": round(dsr, 3),
    }


def _run_panel_backtest(
    spec: dict, strategy_id: str, params: dict, symbol: str, days: int
) -> dict:
    """Run a multi-symbol strategy on its basket and package the same payload."""
    basket, _ = _basket_symbols(symbol)
    closes, benchmark, source = _panel_data(basket, days)
    merged = {**spec["default_params"], **params}
    weights = spec["panel_func"](closes, merged)

    engine = BacktestEngine()
    run = engine.run_panel(closes, weights, benchmark)

    in_market = run.positions != 0
    win_rate = float((run.returns[in_market] > 0).mean()) if in_market.any() else 0.0
    bench_returns = run.benchmark.pct_change().fillna(0.0).values
    risk_free = float(get_settings().backtest_risk_free_rate)
    metrics = compute_metrics(
        run.returns.values,
        bench_returns,
        run.equity.values,
        run.benchmark.values,
        engine.config.initial_capital,
        run.trades,
        win_rate,
        _grid_size(strategy_id),
        risk_free,
    )

    legs = [c for c in weights.columns if c in closes]
    first_weight_bar = next(
        (int(i) for i, row in enumerate(weights[legs].fillna(0.0).values) if np.any(row != 0)),
        len(weights),
    )
    return {
        "strategy": strategy_id,
        "symbol": basket,
        "basket": legs,
        "source": source,
        "params": merged,
        "config": {
            "initial_capital": engine.config.initial_capital,
            "slippage_bps": engine.config.slippage_bps,
            "commission_bps": engine.config.commission_bps,
            "first_signal_bar": first_weight_bar,
            "tradable_bars": len(weights) - first_weight_bar,
        },
        "metrics": metrics,
        "series": {
            "dates": [d.strftime("%Y-%m-%d") for d in run.dates],
            "equity": [round(float(x), 2) for x in run.equity],
            "benchmark": [round(float(x), 2) for x in run.benchmark],
            "drawdown": [round(float(x), 4) for x in run.drawdown],
        },
    }


def _run_panel_optimization(
    spec: dict, strategy_id: str, symbol: str, days: int
) -> dict:
    """Grid sweep of a multi-symbol strategy on its basket."""
    basket, _ = _basket_symbols(symbol)
    closes, benchmark, source = _panel_data(basket, days)
    _, combos = strategies.expand_grid(spec["grid"])
    n_trials = len(combos)
    engine = BacktestEngine()
    risk_free = float(get_settings().backtest_risk_free_rate)

    n_days = len(pd.DataFrame(closes).sort_index().ffill())
    returns_matrix = np.zeros((n_trials, n_days))
    sweep: list[dict] = []
    for i, params in enumerate(combos):
        merged = {**spec["default_params"], **params}
        weights = spec["panel_func"](closes, merged)
        run = engine.run_panel(closes, weights, benchmark)
        returns_matrix[i] = run.returns.values
        sweep.append(
            {
                "params": params,
                "sharpe": round(sharpe_of(run.returns.values, risk_free), 3),
                "cagr": round(cagr(engine.config.initial_capital, float(run.equity.iloc[-1]), n_days), 4),
                "max_drawdown": round(max_drawdown(run.equity.values), 4),
            }
        )

    best_index = int(np.argmax([row["sharpe"] for row in sweep]))
    best_returns = returns_matrix[best_index]
    dsr = deflated_sharpe_of(best_returns, n_trials, risk_free)["probability"]
    oos = cpcv(best_returns)

    return {
        "strategy": strategy_id,
        "symbol": basket,
        "source": source,
        "n_trials": n_trials,
        "best_params": combos[best_index],
        "best_sharpe": sweep[best_index]["sharpe"],
        "sweep": sweep,
        "pbo": round(pbo(returns_matrix), 3),
        "cpcv": oos,
        "cpcv_mean": round(float(np.mean(oos)), 3) if oos else 0.0,
        "cpcv_prob_positive": round(float(np.mean([s > 0 for s in oos])), 3) if oos else 0.0,
        "deflated_sharpe": round(dsr, 3),
    }