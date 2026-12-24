"""Deterministic synthetic market data.

Used only when a live provider is unreachable (offline dev, CI, rate limits).
Prices are seeded random walks so charts still render with plausible, stable
shapes — not per-call randomness.
"""
from __future__ import annotations

import time
import zlib

import numpy as np
import pandas as pd

from ...schemas.market import NewsItem

# Base price per symbol used to seed the synthetic random walk.
_BASE: dict[str, float] = {
    # region ETFs
    "SPY": 604.0, "EWC": 42.0, "EWU": 36.5, "EZU": 50.5,
    "EWJ": 70.0, "FXI": 32.5, "EWY": 63.0, "EWA": 25.5,
    # indices / yields / volatility
    "^GSPC": 6045.0, "^NDX": 21600.0, "^DJI": 43100.0, "^RUT": 2300.0,
    "^STOXX50E": 4950.0, "^FTSE": 8350.0, "^N225": 38700.0, "^HSI": 19800.0,
    "^AXJO": 8400.0,
    "^TNX": 4.21, "^VIX": 14.3,
    "^IRX": 4.32, "^FVX": 4.11, "^TYX": 4.52,
    # FX
    "EURUSD=X": 1.084, "JPY=X": 154.2, "GBPUSD=X": 1.272, "CHF=X": 0.883,
    "AUDUSD=X": 0.652, "CAD=X": 1.406, "NZDUSD=X": 0.586, "EURGBP=X": 0.852,
    "CNY=X": 7.24, "SEK=X": 10.86, "NOK=X": 11.11, "MXN=X": 20.12,
    # commodities / crypto
    "GC=F": 2680.0, "CL=F": 68.5, "BZ=F": 72.1, "NG=F": 3.1, "HG=F": 4.2, "SI=F": 31.5,
    "PL=F": 995.0, "PA=F": 980.0, "ZC=F": 440.0, "ZW=F": 545.0, "KC=F": 328.0, "SB=F": 19.2,
    "BTC-USD": 97250.0, "ETH-USD": 2680.0, "SOL-USD": 188.0, "XRP-USD": 2.18,
    "BNB-USD": 650.0, "ADA-USD": 0.74, "DOGE-USD": 0.17, "AVAX-USD": 36.0,
}

_HEADLINES: list[str] = [
    "Fed officials signal patience on rate cuts amid sticky inflation data",
    "Chipmakers rally as AI demand outlook brightens into year-end",
    "Crude slips on surprise build in US inventories",
    "EURUSD holds range as ECB meeting minutes loom",
    "Treasury yields tick higher ahead of 10Y auction",
    "Equity futures flat as traders await payrolls print",
]
_SOURCES: list[str] = ["WIRE", "ECON", "MKTS", "FX", "RATES"]


def _seed(symbol: str) -> int:
    # CRC32 is stable across processes and Python versions, unlike hash().
    return zlib.crc32(symbol.encode()) & 0xFFFFFFFF


def synthetic_close(symbol: str, n: int = 260) -> pd.Series:
    """Return a deterministic daily close series ending today.

    Yields and VIX oscillate around their base level; equities/commodities drift
    modestly so fallback charts look plausible.
    """
    rng = np.random.default_rng(_seed(symbol))
    base = _BASE.get(symbol, 100.0)
    if symbol in ("^VIX", "^TNX", "^FVX", "^TYX", "^IRX"):
        mean, vol = 0.0, 0.005
    elif symbol.endswith("=X"):
        mean, vol = 0.0001, 0.004
    else:
        mean, vol = 0.0004, 0.009
    returns = rng.normal(mean, vol, n)
    prices = base * np.cumprod(1.0 + returns)
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    return pd.Series(prices, index=index, name=symbol)


def synthetic_news(count: int = 10) -> list[NewsItem]:
    now = time.time()
    return [
        NewsItem(headline=_HEADLINES[i % len(_HEADLINES)], source=_SOURCES[i % len(_SOURCES)], ts=now - i * 41)
        for i in range(count)
    ]