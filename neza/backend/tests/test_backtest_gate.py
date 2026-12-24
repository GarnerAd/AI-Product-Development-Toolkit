"""Unit tests for the backtest gate (deterministic, offline)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest.gate import BacktestGate
from app.services.universe import benchmark_close


def _close(returns: np.ndarray, base: float = 100.0) -> pd.Series:
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=len(returns))
    return pd.Series(base * np.cumprod(1.0 + np.asarray(returns)), index=idx)


def _noise(n: int = 504) -> np.ndarray:
    return np.random.default_rng(1).normal(0.0002, 0.011, n)


def _regime_series(n: int = 504) -> np.ndarray:
    # Alternating strong bull / bear blocks — momentum captures them and trades repeatedly.
    rng = np.random.default_rng(3)
    blocks = 6
    block_len = n // blocks
    r = np.empty(n)
    for b in range(blocks):
        mu = 0.0025 if b % 2 == 0 else -0.002
        r[b * block_len:(b + 1) * block_len] = rng.normal(mu, 0.004, block_len)
    return r


def test_gate_rejects_noise() -> None:
    gate = BacktestGate()
    returns = _noise()
    result = gate.evaluate("momentum_12_1", {"skip": 21, "lookback": 252}, _close(returns), benchmark_close(len(returns)), n_candidates=2)
    assert not result.passed
    assert result.reasons


def test_gate_passes_exploitable_regime() -> None:
    gate = BacktestGate()
    returns = _regime_series()
    result = gate.evaluate("momentum_n", {"lookback": 40}, _close(returns), benchmark_close(len(returns)), n_candidates=1)
    assert result.passed, result.reasons
    assert result.trades >= 2


def test_gate_flags_low_trade_count() -> None:
    gate = BacktestGate()
    returns = _noise()
    result = gate.evaluate("buy_hold", {}, _close(returns), benchmark_close(len(returns)), n_candidates=1)
    assert "trades" in " ".join(result.reasons)  # buy & hold only trades once


def test_gate_reports_the_same_deflation_the_report_shows() -> None:
    """Gate and BTST share one estimator, so neither can call a strategy credible alone.

    With a single candidate the luck bar is zero, so the excess equals the
    Sharpe and the probability is P(SR > 0).
    """
    gate = BacktestGate()
    returns = _regime_series()
    result = gate.evaluate(
        "momentum_n", {"lookback": 40}, _close(returns), benchmark_close(len(returns)), n_candidates=1
    )

    assert 0.0 <= result.dsr <= 1.0
    assert result.deflated_sharpe == pytest.approx(result.sharpe, abs=2e-3)
    assert result.passed, result.reasons
    assert result.dsr >= 0.95  # passing on the ratio scale is credible here too


def test_evaluate_class_pools_the_whole_asset_class() -> None:
    """The weekly walk-forward scores a rule on its class pool, not one name."""
    gate = BacktestGate()
    closes = {
        "A": _close(_regime_series()),
        "B": _close(_regime_series()),
        "C": _close(_regime_series()),
    }
    result = gate.evaluate_class(
        "momentum_n", {"lookback": 40}, closes, benchmark_close(504), n_candidates=1
    )

    assert result.passed, result.reasons
    assert result.trades >= 2  # trade counts aggregate across the class



def test_more_trials_raise_the_bar_and_lower_the_probability() -> None:
    """The deflation has to actually bite when candidates multiply."""
    from app.services.backtest.metrics import deflated_sharpe_of

    # Centered noise with a pinned daily mean: a realised Sharpe of ~0.22 is
    # strong enough to distinguish from the 50-trial bar (~0.12) without
    # either probability saturating at 1.0.
    rng = np.random.default_rng(11)
    returns = rng.normal(0.0, 0.011, 504)
    returns = returns - returns.mean() + 0.00015
    one = deflated_sharpe_of(returns, 1)
    many = deflated_sharpe_of(returns, 50)

    assert one["bar"] == 0.0
    assert many["bar"] > one["bar"]
    assert many["excess"] < one["excess"]
    assert many["probability"] < one["probability"]


def test_crypto_screens_are_looser_than_the_equity_screens(monkeypatch: pytest.MonkeyPatch) -> None:
    """BTC/DOGE failed the -20% equity drawdown screen alone; crypto gets its
    own bars so the 24/7 book can trade, while the equity screens stay strict."""
    from types import SimpleNamespace

    import app.services.backtest.gate as gate_module

    monkeypatch.setattr(
        gate_module,
        "get_settings",
        lambda: SimpleNamespace(
            backtest_risk_free_rate=0.0,
            backtest_min_deflated_sharpe=1.0,
            backtest_min_dsr=0.95,
            backtest_max_drawdown=0.20,
            backtest_min_oos_sharpe=0.0,
            backtest_min_wf_ratio=0.50,
            backtest_require_real_data=True,
            backtest_crypto_min_deflated_sharpe=0.25,
            backtest_crypto_min_dsr=0.60,
            backtest_crypto_max_drawdown=0.45,
            backtest_crypto_min_oos_sharpe=-0.05,
            backtest_crypto_min_wf_ratio=0.33,
        ),
    )

    gate = BacktestGate()
    rng = np.random.default_rng(11)
    returns = rng.normal(0.0015, 0.006, 504)

    equity = gate._verdict(returns, max_dd=-0.30, trades=20, n_candidates=1, asset_class="equity")
    crypto = gate._verdict(returns, max_dd=-0.30, trades=20, n_candidates=1, asset_class="crypto")

    assert not equity.passed
    assert any("max drawdown -30.0% ≤ -20%" in r for r in equity.reasons)
    assert crypto.passed  # -30% sits inside crypto's -45% allowance


def test_asset_class_follows_the_strategy_then_the_symbol() -> None:
    from app.services.backtest import strategies as reg
    from app.services.backtest.gate import _asset_class

    assert _asset_class(reg.get_strategy("breakout"), "BTC/USD") == "crypto"
    assert _asset_class(reg.get_strategy("momentum_n"), "AAPL") == "equity"
    assert _asset_class(reg.get_strategy("tsmom_vol_target"), "BTC/USD") == "crypto"
    assert _asset_class(reg.get_strategy("tsmom_vol_target"), "AAPL") == "equity"
    assert _asset_class(reg.get_strategy("xsec_momentum"), None) == "equity"