"""Tests for the panel engine, gate provenance, cost model, and new strategy math."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import strategies
from app.services.backtest.engine import BacktestConfig, BacktestEngine
from app.services.backtest.gate import BacktestGate


def _series(returns: np.ndarray, base: float = 100.0) -> pd.Series:
    idx = pd.bdate_range("2024-01-02", periods=len(returns))
    return pd.Series(base * np.cumprod(1.0 + np.asarray(returns)), index=idx)


def _regime(n: int = 504) -> np.ndarray:
    rng = np.random.default_rng(3)
    blocks = 6
    block_len = n // blocks
    r = np.empty(n)
    for b in range(blocks):
        mu = 0.0025 if b % 2 == 0 else -0.002
        r[b * block_len:(b + 1) * block_len] = rng.normal(mu, 0.004, block_len)
    return r


# --- cost model -------------------------------------------------------------


def test_for_symbol_cost_model_matches_asset_class() -> None:
    """Equity and crypto pay different spreads; crypto pays 5x."""
    equity = BacktestConfig.for_symbol("AAPL")
    crypto = BacktestConfig.for_symbol("BTC/USD")

    assert equity.commission_bps == 0.0  # spread is modelled as slippage, not both
    assert crypto.commission_bps == 0.0
    assert equity.slippage_bps == pytest.approx(5.0)
    assert crypto.slippage_bps == pytest.approx(25.0)


def test_explicit_gate_config_wins_over_the_cost_model() -> None:
    gate = BacktestGate(BacktestConfig(slippage_bps=1.0, commission_bps=1.0))
    assert gate._engine_for("BTC/USD").config.slippage_bps == pytest.approx(1.0)


def test_crypto_costs_more_than_equity_on_the_same_signal() -> None:
    close = _series(_regime(300))
    signal = pd.Series(np.tile([1.0, 0.0], 150), index=close.index)
    same = BacktestEngine(BacktestConfig.for_symbol("AAPL")).run(close, signal)
    crypto = BacktestEngine(BacktestConfig.for_symbol("BTC/USD")).run(close, signal)
    assert crypto.equity.iloc[-1] < same.equity.iloc[-1]


# --- panel engine -----------------------------------------------------------


def test_run_panel_shifts_weights_and_counts_each_leg_as_a_trade() -> None:
    closes = {
        "A": _series(np.full(60, 0.001)),
        "B": _series(np.full(60, 0.002)),
    }
    index = closes["A"].index
    a = np.zeros(60)
    b = np.zeros(60)
    a[:30] = 1.0
    b[30:40] = 1.0
    weights = pd.DataFrame({"A": a, "B": b}, index=index)

    free = BacktestEngine(BacktestConfig(slippage_bps=0.0, commission_bps=0.0)).run_panel(closes, weights)
    costly = BacktestEngine(BacktestConfig(slippage_bps=5.0, commission_bps=0.0)).run_panel(closes, weights)

    assert free.positions.iloc[0] == 0.0  # a weight at t is held from t+1
    assert free.trade_count == 4  # A in; A out + B in; B out → per-leg, not per-day
    assert costly.equity.iloc[-1] < free.equity.iloc[-1]


def test_run_panel_rejects_disjoint_weights() -> None:
    closes = {"A": _series(np.full(30, 0.001))}
    weights = pd.DataFrame({"Z": np.ones(30)}, index=closes["A"].index)
    with pytest.raises(ValueError):
        BacktestEngine().run_panel(closes, weights)


# --- gate provenance --------------------------------------------------------


def test_gate_rejects_synthetic_history_however_good_the_numbers() -> None:
    close = _series(_regime(504))
    gate = BacktestGate()
    real = gate.evaluate("momentum_n", {"lookback": 40}, close, close, n_candidates=1, source="real")
    synthetic = gate.evaluate("momentum_n", {"lookback": 40}, close, close, n_candidates=1, source="synthetic")

    assert real.passed, real.reasons
    assert not synthetic.passed
    assert any("not real bars" in r for r in synthetic.reasons)
    assert synthetic.source == "synthetic"


def test_evaluate_panel_charges_the_trial_count_like_a_single_asset() -> None:
    closes = {"A": _series(_regime(504)), "B": _series(_regime(504))}
    gate = BacktestGate()
    one = gate.evaluate_panel("xsec_momentum", {"lookback": 63}, closes, closes["A"], n_candidates=1)
    many = gate.evaluate_panel("xsec_momentum", {"lookback": 63}, closes, closes["A"], n_candidates=12)

    assert many.deflated_sharpe < one.deflated_sharpe
    assert many.dsr <= one.dsr
    assert many.source == "real"


def test_evaluate_panel_rejects_synthetic_history() -> None:
    closes = {"A": _series(_regime(504)), "B": _series(_regime(504))}
    result = BacktestGate().evaluate_panel(
        "xsec_momentum", {"lookback": 63}, closes, closes["A"], source="synthetic"
    )
    assert not result.passed
    assert any("not real bars" in reason for reason in result.reasons)


def test_evaluate_panel_refuses_a_single_asset_strategy() -> None:
    close = _series(_regime(200))
    with pytest.raises(KeyError):
        BacktestGate().evaluate_panel("momentum_n", {"lookback": 40}, {"A": close}, close)


# --- new strategy math ------------------------------------------------------


def test_xsec_momentum_holds_its_book_between_rebalances() -> None:
    """A book that only exists on rebalance bars would be held 1 day in 5."""
    up = _series(np.full(260, 0.0015))
    closes = {name: up for name in ("A", "B", "C", "D")}
    weights = strategies.xsec_momentum(closes, {"lookback": 63, "rebalance_days": 5, "top_k": 2})

    held = weights.sum(axis=1)
    after_warmup = held.iloc[70:]
    assert (after_warmup > 0).all(), "the book must not go flat between rebalances"
    assert after_warmup.max() == pytest.approx(1.0)


def test_xsec_momentum_stays_in_cash_when_everything_falls() -> None:
    down = _series(np.full(260, -0.002))
    closes = {name: down for name in ("A", "B", "C")}
    weights = strategies.xsec_momentum(closes, {"lookback": 63, "rebalance_days": 5, "top_k": 2})
    assert weights.abs().sum().sum() == 0.0


def test_tsmom_is_flat_on_a_flat_series() -> None:
    flat = pd.Series(100.0, index=pd.bdate_range("2024-01-02", periods=300))
    signal = strategies.tsmom_vol_target(flat, {})
    assert signal.abs().max() == 0.0  # no drift, no momentum, no position


def test_tsmom_shrinks_the_bet_when_volatility_rises() -> None:
    calm = _series(np.full(300, 0.001))
    rng = np.random.default_rng(5)
    choppy = _series(0.001 + rng.normal(0.0, 0.03, 300))
    calm_sig = strategies.tsmom_vol_target(calm, {"target_vol": 0.15, "vol_window": 63})
    choppy_sig = strategies.tsmom_vol_target(choppy, {"target_vol": 0.15, "vol_window": 63})
    assert calm_sig.iloc[-1] > choppy_sig.iloc[-1]
    assert 0.0 <= choppy_sig.iloc[-1] <= 1.0


def test_rsi2_never_uses_a_future_bar() -> None:
    """Truncating the series must not change any signal computed before the cut."""
    close = _series(_regime(400))
    full = strategies.rsi2_trend_reversal(close, {})
    cut = 300
    partial = strategies.rsi2_trend_reversal(close.iloc[:cut], {})
    assert full.iloc[:cut].equals(partial)


def test_rsi2_stays_flat_when_price_is_below_its_trend() -> None:
    down = _series(np.full(300, -0.001))
    signal = strategies.rsi2_trend_reversal(down, {"trend_ma": 200})
    assert signal.abs().sum() == 0.0