"""Deterministic synthetic OHLCV data for backtesting.

yfinance is rate-limited in many sandboxed/CI environments, so the backtester
runs on reproducible synthetic bars by default. The engine only consumes the
`close` column, so swapping in real bars later is a drop-in change.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd


def _seed(key: str) -> int:
    # CRC32 is stable across processes and Python versions, unlike hash().
    return zlib.crc32(key.encode()) & 0xFFFFFFFF


def generate_ohlcv(
    symbol: str,
    n: int = 756,
    base: float = 100.0,
    drift: float = 0.0003,
    vol: float = 0.012,
) -> pd.DataFrame:
    """Generate a deterministic daily OHLCV frame ending today."""
    rng = np.random.default_rng(_seed(symbol))
    returns = rng.normal(drift, vol, n)
    close = base * np.cumprod(1.0 + returns)

    overnight = rng.normal(0.0, vol * 0.25, n)
    open_ = np.empty(n)
    open_[0] = close[0]
    open_[1:] = close[:-1] * (1.0 + overnight[1:])

    spread = np.abs(rng.normal(0.0, vol * 0.5, n))
    high = np.maximum(open_, close) * (1.0 + spread)
    low = np.minimum(open_, close) * (1.0 - spread)
    volume = (1_000_000 * (1.0 + 3.0 * np.abs(returns) / vol)).round().astype(int)

    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=index,
    )


def generate_benchmark(n: int = 756, base: float = 100.0, vol: float = 0.011) -> pd.Series:
    """A separate market track used as the SPY-style buy-and-hold benchmark."""
    rng = np.random.default_rng(_seed("BENCHMARK"))
    returns = rng.normal(0.00035, vol, n)
    close = base * np.cumprod(1.0 + returns)
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    return pd.Series(close, index=index, name="BENCH")