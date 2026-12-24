"""Technical indicators used by the analyst and strategy agents."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def momentum(close: pd.Series, n: int) -> pd.Series:
    return close / close.shift(n) - 1.0


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0).rolling(n).mean()
    loss = (-delta.clip(upper=0.0)).rolling(n).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return 100.0 - 100.0 / (1.0 + rs)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """Average true range: mean of the last `n` true ranges (price units)."""
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return true_range.rolling(n).mean()


def max_drawdown(close: pd.Series) -> float:
    """Worst peak-to-trough decline of the series, as a negative fraction."""
    series = pd.Series(close, dtype=float).dropna()
    if series.empty:
        return 0.0
    peak = series.cummax()
    return float((series / peak - 1.0).min())


def realized_vol(returns: np.ndarray) -> float:
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    if r.size < 2:
        return 0.0
    return float(r.std(ddof=1) * math.sqrt(252))


def autocorrelation(returns: np.ndarray, lag: int = 1) -> float:
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    if r.size < lag + 2:
        return 0.0
    x, y = r[:-lag], r[lag:]
    denom = float(np.std(x, ddof=1) * np.std(y, ddof=1))
    if denom == 0:
        return 0.0
    return float(np.corrcoef(x, y)[0, 1])