"""Value-at-Risk (historical / parametric / Monte Carlo) + Kupiec test.

The Kupiec p-value uses the chi-square(1) CDF identity F(x;1) = erf(sqrt(x/2)),
so no scipy is required. A value below ~0.05 means the VaR model is mis-calibrated.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .definitions import HOLDINGS, NAV

# Standard-normal left-tail quantiles for the two supported confidence levels.
Z_QUANTILE = {0.95: -1.6448536269514722, 0.99: -2.3263478740408408}
_SYMBOLS = [h.symbol for h in HOLDINGS]
_W = np.array([h.market_value / NAV for h in HOLDINGS])


def portfolio_returns(returns: pd.DataFrame, weights: np.ndarray | None = None) -> np.ndarray:
    """Weighted portfolio return series.

    With no weights this is the demo book; callers with a real book pass their
    own weights so the same VaR machinery applies to any holdings.
    """
    if weights is None:
        return returns[_SYMBOLS].values @ _W
    return returns.values @ np.asarray(weights, dtype=float)


def var_methods(
    returns: pd.DataFrame,
    weights: np.ndarray | None = None,
    nav: float | None = None,
) -> list[dict]:
    symbols = _SYMBOLS if weights is None else list(returns.columns)
    w = _W if weights is None else np.asarray(weights, dtype=float)
    value = NAV if nav is None else float(nav)

    pr = portfolio_returns(returns, None if weights is None else w)
    mu = float(pr.mean())
    sigma = float(pr.std(ddof=1)) if pr.size > 1 else 0.0

    # Monte Carlo: joint-normal simulation via Cholesky of the sample covariance.
    cov = np.cov(returns[symbols].values, rowvar=False, ddof=1)
    cov = np.atleast_2d(cov) + np.eye(len(symbols)) * 1e-12
    chol = np.linalg.cholesky(cov)
    rng = np.random.default_rng(7)
    draws = chol @ rng.normal(0.0, 1.0, size=(len(symbols), 20000))
    mc = w @ draws

    out: list[dict] = []
    for confidence in (0.95, 0.99):
        z = Z_QUANTILE[confidence]
        parametric = -(mu + z * sigma) * value
        historical = -float(np.quantile(pr, 1.0 - confidence)) * value
        monte_carlo = -float(np.quantile(mc, 1.0 - confidence)) * value
        for method, result in (
            ("historical", historical),
            ("parametric", parametric),
            ("monte_carlo", monte_carlo),
        ):
            out.append({
                "method": method,
                "confidence": confidence,
                "horizon_days": 1,
                "value_usd": round(result, 2),
                "value_pct": round(result / value, 4) if value else 0.0,
            })
    return out


def kupiec(pr: np.ndarray, confidence: float = 0.95, window: int = 250) -> dict:
    """Backtest a rolling 1-day parametric VaR and run the Kupiec proportion test."""
    scale = -Z_QUANTILE[confidence]  # positive 1.6449 / 2.3263
    p = 1.0 - confidence
    breaches = 0
    observations = 0
    for t in range(window, len(pr)):
        sigma = float(pr[t - window:t].std(ddof=1))
        if sigma <= 0:
            continue
        if pr[t] < -scale * sigma:
            breaches += 1
        observations += 1

    # Likelihood-ratio statistic with the convention 0 * log 0 = 0.
    if observations == 0:
        lr = 0.0
    elif breaches == 0:
        lr = -2.0 * observations * math.log(1.0 - p)
    elif breaches >= observations:
        lr = -2.0 * observations * math.log(p)
    else:
        q = breaches / observations
        lr = 2.0 * (breaches * math.log(q / p) + (observations - breaches) * math.log((1.0 - q) / (1.0 - p)))

    p_value = 1.0 - math.erf(math.sqrt(max(lr, 0.0) / 2.0))
    return {
        "confidence": confidence,
        "p_value": round(p_value, 4),
        "breaches": int(breaches),
        "observations": int(observations),
    }