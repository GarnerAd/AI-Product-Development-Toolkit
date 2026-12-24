"""Unit tests for the backtesting engine, metrics, validation, and service.

Fully offline — the engine and strategies run on deterministic synthetic data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import metrics, service, strategies, synthetic, validation
from app.services.backtest.engine import BacktestConfig, BacktestEngine


def test_buy_hold_tracks_underlying_without_costs() -> None:
    close = synthetic.generate_ohlcv("SPY", n=300)["close"]
    engine = BacktestEngine(BacktestConfig(slippage_bps=0.0, commission_bps=0.0))
    run = engine.run(close, strategies.buy_hold(close, {}))
    # benchmark defaults to the same close series, so no-cost buy & hold matches.
    assert run.equity.iloc[-1] == pytest.approx(run.benchmark.iloc[-1], rel=1e-9)


def test_slippage_and_commission_reduce_equity() -> None:
    close = synthetic.generate_ohlcv("SPY", n=300)["close"]
    churn = pd.Series(np.tile([1.0, 0.0], 150), index=close.index)  # trade every day
    free = BacktestEngine(BacktestConfig(slippage_bps=0.0, commission_bps=0.0)).run(close, churn)
    costly = BacktestEngine(BacktestConfig(slippage_bps=5.0, commission_bps=2.0)).run(close, churn)
    assert costly.equity.iloc[-1] < free.equity.iloc[-1]


def test_signal_is_shifted_no_lookahead() -> None:
    close = synthetic.generate_ohlcv("SPY", n=50)["close"]
    run = BacktestEngine(BacktestConfig(slippage_bps=0.0, commission_bps=0.0)).run(close, strategies.buy_hold(close, {}))
    # A signal at t becomes a position at t+1, so day 0 is always flat.
    assert run.positions.iloc[0] == 0.0
    assert (run.positions.iloc[1:] == 1.0).all()


def test_metrics_bounded() -> None:
    ohlcv = synthetic.generate_ohlcv("SPY", n=400)
    close, bench = ohlcv["close"], synthetic.generate_benchmark(n=400)
    run = BacktestEngine().run(close, strategies.momentum_n(close, {"lookback": 90}), bench)
    m = metrics.compute_metrics(
        run.returns.values,
        bench.pct_change().fillna(0.0).values,
        run.equity.values,
        run.benchmark.values,
        100_000.0,
        run.trades,
        0.5,
        4,
    )
    assert -1.0 < m["max_drawdown"] <= 0.0
    assert 0.0 <= m["psr"] <= 1.0
    assert 0.0 <= m["deflated_sharpe"] <= 1.0
    assert m["final_equity"] > 0


def test_deflated_sharpe_math() -> None:
    assert metrics.expected_max_sharpe(1) == 0.0
    assert metrics.expected_max_sharpe(100) > metrics.expected_max_sharpe(10)
    assert 0.0 <= metrics.deflated_sharpe_ratio(1.0, 0.0, 3.0, 500, 100) <= 1.0
    assert 0.0 <= metrics.probabilistic_sharpe_ratio(1.0, 0.0, 0.0, 3.0, 500) <= 1.0


def test_luck_bar_scales_with_the_sample_length() -> None:
    """sqrt(2 ln N) is an expectation over standardised draws, so the bar a
    Sharpe must clear decays with sqrt(T). Charged raw, three trials cost 1.48
    against an annualised Sharpe and no grid search could ever approve."""
    assert metrics.luck_bar(1, 400) == 0.0
    assert metrics.luck_bar(3, 400) == pytest.approx(metrics.expected_max_sharpe(3) / 20.0)
    assert metrics.luck_bar(3, 1600) == pytest.approx(metrics.luck_bar(3, 400) / 2.0)
    assert metrics.luck_bar(50, 400) > metrics.luck_bar(3, 400)


def test_deflated_sharpe_uses_the_scaled_bar() -> None:
    returns = np.random.default_rng(2).normal(0.0, 0.01, 900)

    stats = metrics.deflated_sharpe_of(returns, 9)

    assert stats["bar"] == pytest.approx(metrics.expected_max_sharpe(9) / 30.0)
    assert stats["excess"] == pytest.approx(stats["sharpe"] - stats["bar"])


def test_pbo_and_cpcv_bounded() -> None:
    rng = np.random.default_rng(0)
    matrix = rng.normal(0.0004, 0.01, (10, 300))
    pbo_value = validation.pbo(matrix)
    assert 0.0 <= pbo_value <= 1.0
    cpcv_values = validation.cpcv(matrix[0])
    assert len(cpcv_values) >= 1


def test_service_run_and_optimize() -> None:
    result = service.run_backtest("momentum_12_1", {}, "SPY", 400)
    assert result["metrics"]["final_equity"] > 0
    assert len(result["series"]["equity"]) == 400

    opt = service.run_optimization("momentum_n", "SPY", 400)
    assert opt["n_trials"] == 4
    assert len(opt["sweep"]) == 4
    assert opt["best_params"] in [{"lookback": x} for x in [21, 63, 126, 252]]
    assert 0.0 <= opt["pbo"] <= 1.0
    assert opt["deflated_sharpe"] >= 0.0