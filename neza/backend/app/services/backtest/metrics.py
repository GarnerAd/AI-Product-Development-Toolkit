"""Performance and statistical metrics for backtests.

Implemented with numpy only (no scipy) so the metric math — including the
deflated Sharpe machinery — is explicit, auditable, and unit-testable.
"""
from __future__ import annotations

import math

import numpy as np

TRADING_DAYS = 252


def _moments(r: np.ndarray) -> tuple[float, float, float, float, int]:
    """Return (mean, std, skew, kurtosis, n) for a return series."""
    x = np.asarray(r, dtype=float)
    n = int(x.size)
    if n < 2:
        return 0.0, 0.0, 0.0, 0.0, n
    mean = float(x.mean())
    std = float(x.std(ddof=1))
    if std == 0.0:
        return mean, 0.0, 0.0, 0.0, n
    # population moments for skew/kurtosis (Fisher kurtosis, =3 for normal)
    m3 = float(((x - mean) ** 3).mean())
    m4 = float(((x - mean) ** 4).mean())
    skew = m3 / (std**3)
    kurt = m4 / (std**4)
    return mean, std, skew, kurt, n


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def expected_max_sharpe(n_trials: int) -> float:
    """Asymptotic expected maximum Sharpe across N Gaussian trials.

    E[max SR] ≈ sqrt(2 ln N) is the first-order extreme-value term from
    Bailey & López de Prado (2014, Gaussian returns). Higher-order skew/kurtosis
    corrections can be layered on without changing this interface.

    Note this is the *unscaled* term: the luck bar a Sharpe has to clear also
    shrinks with the square root of the sample length (a Sharpe is a mean over
    standard deviation, so more observations tighten any estimate of it). Call
    `deflated_sharpe_of`/`deflated_sharpe_ratio` for the scaled bar.
    """
    if n_trials <= 1:
        return 0.0
    return math.sqrt(2.0 * math.log(n_trials))


def luck_bar(n_trials: int, n_obs: int) -> float:
    """The Sharpe bar N trials must clear on a sample of n_obs returns.

    E[max Sharpe over N trials] ≈ sqrt(2 ln N) / sqrt(T): the extreme-value
    term is an expectation over *standardised* draws, so it decays with the
    sample length. Charging the unscaled sqrt(2 ln N) — 1.48 for three trials
    — against an annualised Sharpe made any grid search mathematically
    unapprovable, because no real strategy holds a 1.5-2.1 Sharpe on a
    held-out tail. On 260 observations the same three trials cost ~0.09.
    """
    if n_trials <= 1 or n_obs < 2:
        return 0.0
    return expected_max_sharpe(n_trials) / math.sqrt(n_obs)


def probabilistic_sharpe_ratio(
    sr: float,
    target_sr: float,
    skew: float,
    kurt: float,
    n: int,
) -> float:
    """Probabilistic Sharpe Ratio: P(SR > target_sr) under non-normal returns."""
    if n < 2:
        return 0.5
    denom = math.sqrt(1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr * sr)
    if denom <= 0.0:
        return 0.5
    z = (sr - target_sr) * math.sqrt(n - 1) / denom
    return norm_cdf(z)


def deflated_sharpe_ratio(sr: float, skew: float, kurt: float, n: int, n_trials: int) -> float:
    """PSR evaluated against the expected best Sharpe among n_trials trials."""
    return probabilistic_sharpe_ratio(sr, luck_bar(n_trials, n), skew, kurt, n)


def sharpe_of(returns: np.ndarray, risk_free: float = 0.0) -> float:
    """Annualized Sharpe of daily returns.

    `risk_free` is an *annual* rate (0.04 = 4%). It defaults to 0.0 so existing
    gate thresholds, which were calibrated against a raw return/volatility
    ratio, keep their meaning; set it explicitly to get a textbook Sharpe.
    """
    x = np.asarray(returns, dtype=float)
    if x.size < 2:
        return 0.0
    sd = float(x.std(ddof=1))
    if sd == 0.0:
        return 0.0
    excess = x.mean() - risk_free / TRADING_DAYS
    return float(excess / sd * math.sqrt(TRADING_DAYS))


def cagr(initial: float, final: float, n_periods: int) -> float:
    """Net annualized compound growth rate, as a fraction."""
    if initial <= 0 or n_periods <= 0:
        return 0.0
    return (final / initial) ** (TRADING_DAYS / n_periods) - 1.0


def max_drawdown(equity: np.ndarray) -> float:
    x = np.asarray(equity, dtype=float)
    if x.size == 0:
        return 0.0
    running_max = np.maximum.accumulate(x)
    dd = x / running_max - 1.0
    return float(dd.min())


def alpha_beta(
    strategy_returns: np.ndarray,
    benchmark_returns: np.ndarray,
    risk_free: float = 0.0,
) -> tuple[float, float]:
    """CAPM alpha (annualized) and beta from daily returns.

    `risk_free` is an *annual* rate. At the default 0.0 this is the plain
    `mean(s) - beta * mean(b)` regression; with a rate set it becomes Jensen's
    alpha against the benchmark's excess return.
    """
    s = np.asarray(strategy_returns, dtype=float)
    b = np.asarray(benchmark_returns, dtype=float)
    n = min(s.size, b.size)
    s, b = s[:n], b[:n]
    if n < 2:
        return 0.0, 0.0
    var_b = float(b.var())
    if var_b == 0.0:
        return 0.0, 0.0
    rf_daily = risk_free / TRADING_DAYS
    beta = float(np.cov(s, b, ddof=1)[0, 1] / var_b)
    alpha_daily = float((s.mean() - rf_daily) - beta * (b.mean() - rf_daily))
    alpha_annual = alpha_daily * TRADING_DAYS
    return alpha_annual, beta


def deflated_sharpe_of(
    returns: np.ndarray,
    n_trials: int,
    risk_free: float = 0.0,
) -> dict:
    """The single definition of the deflation, shared by BTST and the gate.

    Returns the Sharpe, the luck bar it must clear, the excess over that bar,
    and the probability of clearing it. The two screens used to compute this
    differently — the gate subtracted the bar and compared it to 1.0, the report
    converted it to a probability — so the same strategy could look credible in
    one and marginal in the other.
    """
    x = np.asarray(returns, dtype=float)
    _, _, skew, kurt, n = _moments(x)
    trials = max(int(n_trials), 1)
    sharpe = sharpe_of(x, risk_free)
    bar = luck_bar(trials, n)
    return {
        "sharpe": sharpe,
        "bar": bar,
        "excess": sharpe - bar,
        "probability": deflated_sharpe_ratio(sharpe, skew, kurt, n, trials),
        "trials": trials,
    }


def compute_metrics(
    returns: np.ndarray,
    benchmark_returns: np.ndarray,
    equity: np.ndarray,
    benchmark_equity: np.ndarray,
    initial_capital: float,
    trades: int,
    win_rate: float,
    n_trials: int = 1,
    risk_free: float = 0.0,
) -> dict:
    """Bundle the headline metrics into a dict for the response schema.

    `win_rate` is a *day* statistic (share of in-market days that closed up),
    passed in by the caller; `trades` is the trade count. They measure different
    things, so the UI labels them separately.

    `n_trials` is reported back so a deflated Sharpe of 0% is interpretable: it
    is the number of configurations the haircut is divided across.
    """
    n = int(returns.size)
    mean, std, skew, kurt, _ = _moments(returns)
    sr = sharpe_of(returns, risk_free)
    dd = max_drawdown(equity)
    alpha, beta = alpha_beta(returns, benchmark_returns, risk_free)
    final = float(equity[-1]) if equity.size else initial_capital
    # Same estimator the gate uses, so "0%" means the same thing on both screens.
    deflated = deflated_sharpe_of(returns, n_trials, risk_free)

    return {
        "initial_capital": initial_capital,
        "final_equity": round(final, 2),
        "cagr": round(cagr(initial_capital, final, n), 4),
        "sharpe": round(sr, 3),
        "deflated_sharpe": round(deflated["probability"], 3),
        "psr": round(probabilistic_sharpe_ratio(sr, 0.0, skew, kurt, n), 3),
        "max_drawdown": round(dd, 4),
        "alpha": round(alpha, 4),
        "beta": round(beta, 3),
        "volatility": round(std * math.sqrt(TRADING_DAYS), 4),
        "win_rate": round(win_rate, 3),
        "trades": int(trades),
        "n_trials": int(n_trials),
        "risk_free": round(risk_free, 4),
        "benchmark_cagr": round(cagr(initial_capital, float(np.asarray(benchmark_equity)[-1]), n), 4),
    }