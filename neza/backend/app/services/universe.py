"""Tradable universe and price series for the agent pipeline.

Series come from real Alpaca daily bars when available, and fall back to a
deterministic seeded random walk when they are not (offline, rate-limited, or
a symbol the provider does not serve). The synthetic path exists so tests are
reproducible; it must never be the thing a live order is based on.

Crypto pairs are included because they are the only instruments that trade at
the weekend — without them the loop has nothing legitimate to do from Friday's
close until Monday's open.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

from .market_data.bars import bar_symbol, closes_for, real_bars_enabled
# (symbol, sector)
UNIVERSE: list[tuple[str, str]] = [
    ("AAPL", "Technology"), ("MSFT", "Technology"), ("NVDA", "Technology"), ("META", "Technology"),
    ("GOOGL", "Technology"), ("TSLA", "Consumer"), ("AMZN", "Consumer"), ("PG", "Consumer"),
    ("KO", "Consumer"), ("JPM", "Financials"), ("V", "Financials"), ("BAC", "Financials"),
    ("XOM", "Energy"), ("CVX", "Energy"), ("JNJ", "Health Care"), ("PFE", "Health Care"),
]

# The rest of the dashboard is indices, FX and commodities. The spot
# instruments themselves are not tradable through the broker (^GSPC, EURUSD=X
# and GC=F all 404 on Alpaca), so the loop trades the funds that track them:
# SPY for the S&P, GLD for gold, UUP for the dollar. One sleeve per dashboard
# panel, and each sleeve is its own sector so four correlated US index funds
# cannot read as four independent positions to the exposure cap.
INDEX_ETFS: list[tuple[str, str]] = [
    ("SPY", "Indices"), ("QQQ", "Indices"), ("DIA", "Indices"), ("IWM", "Indices"),
]
COMMODITY_ETFS: list[tuple[str, str]] = [
    ("GLD", "Commodities"), ("SLV", "Commodities"), ("USO", "Commodities"),
    ("UNG", "Commodities"), ("DBC", "Commodities"), ("DBA", "Commodities"),
]
FX_ETFS: list[tuple[str, str]] = [
    ("UUP", "FX"), ("FXE", "FX"), ("FXY", "FX"), ("FXB", "FX"),
    ("FXF", "FX"), ("FXA", "FX"), ("FXC", "FX"),
]
# The region heatmap's representatives minus SPY, which is in the index sleeve.
REGION_ETFS: list[tuple[str, str]] = [
    ("EWC", "Region"), ("EWU", "Region"), ("EZU", "Region"), ("EWJ", "Region"),
    ("FXI", "Region"), ("EWY", "Region"), ("EWA", "Region"),
]
MARKET_ETFS: list[tuple[str, str]] = INDEX_ETFS + COMMODITY_ETFS + FX_ETFS + REGION_ETFS

# Alpaca crypto symbols use the PAIR/USD form. All are 24/7.
CRYPTO_UNIVERSE: list[tuple[str, str]] = [
    ("BTC/USD", "Crypto"),
    ("ETH/USD", "Crypto"),
    ("SOL/USD", "Crypto"),
    ("XRP/USD", "Crypto"),
    ("ADA/USD", "Crypto"),
    ("DOGE/USD", "Crypto"),
    ("AVAX/USD", "Crypto"),
]

# Everything the loop may trade or price.
TRADABLE: list[tuple[str, str]] = UNIVERSE + MARKET_ETFS + CRYPTO_UNIVERSE

SECTOR_ETFS: dict[str, str] = {
    "Technology": "XLK", "Energy": "XLE", "Financials": "XLF",
    "Health Care": "XLV", "Consumer": "XLP",
    # The macro sleeves are already ETFs: the sleeve's strength is its
    # bellwether's momentum (SPY for indices, UUP for the dollar).
    "Indices": "SPY", "Commodities": "DBC", "FX": "UUP", "Region": "EFA",
}

_HISTORY = 750

# Internal benchmark keys are not instruments; never ask the provider for them.
_SYNTHETIC_KEYS = ("SPX_MARKET", "BENCH_MARKET")


def _seed(key: str) -> int:
    return zlib.crc32(key.encode()) & 0xFFFFFFFF


def _ar_coef(key: str) -> float:
    rng = np.random.default_rng(_seed(key) ^ 0xABCDEF)
    roll = float(rng.random())
    if roll < 0.45:
        return 0.22   # trending (momentum-friendly)
    if roll < 0.60:
        return -0.20  # mean-reverting
    return 0.04       # near-random


def _real_closes(key: str) -> pd.Series | None:
    """Real daily closes, or None when real data is unavailable or disabled."""
    if key in _SYNTHETIC_KEYS or not real_bars_enabled():
        return None
    # Brokers report crypto holdings without the slash ("ETHUSD") while the bars
    # API uses "ETH/USD". Without the second lookup the miss is silent and the
    # caller gets a synthetic random walk: `_stage_order` priced ETH at 142
    # instead of 1472 and would have sized a $44 order as $460.
    candidates = dict.fromkeys((key, bar_symbol(key, "crypto")))
    for symbol in candidates:
        try:
            series = closes_for(symbol)
        except Exception:  # noqa: BLE001 — fall back rather than fail the loop
            continue
        if series is not None and len(series):
            return series
    return None


def real_close_series(key: str) -> pd.Series | None:
    """Real daily closes, or None — never a synthetic fallback.

    The gate calls this, not `close_series`, so a strategy can never be
    approved on a seeded random walk.
    """
    return _real_closes(key)


def returns_series(key: str, n: int = _HISTORY) -> pd.Series:
    real = _real_closes(key)
    if real is not None:
        returns = real.pct_change().dropna()
        if len(returns) >= 60:
            return returns.tail(n)

    rng = np.random.default_rng(_seed(key))
    ar = _ar_coef(key)
    mu = 0.0007 if ar >= 0 else 0.0002
    epsilon = rng.normal(0.0, 0.011, n)
    r = np.empty(n)
    r[0] = epsilon[0]
    for t in range(1, n):
        r[t] = mu + ar * r[t - 1] + epsilon[t]
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    return pd.Series(r, index=index, name=key)


def close_series(key: str, n: int = _HISTORY, base: float = 100.0) -> pd.Series:
    real = _real_closes(key)
    if real is not None:
        return real.tail(n)

    r = returns_series(key, n)
    return pd.Series(base * np.cumprod(1.0 + r), index=r.index, name=key)


def market_index_returns(n: int = _HISTORY) -> pd.Series:
    """Broad-market return series used for the regime model and benchmark."""
    real = _real_closes("SPY")
    if real is not None:
        returns = real.pct_change().dropna()
        if len(returns) >= 60:
            return returns.tail(n)
    return returns_series("SPX_MARKET", n)


def benchmark_close(n: int = _HISTORY, base: float = 100.0) -> pd.Series:
    real = _real_closes("SPY")
    if real is not None:
        return real.tail(n)

    r = market_index_returns(n)
    return pd.Series(base * np.cumprod(1.0 + r), index=r.index, name="BENCH_MARKET")
