"""Mock market-data provider for Phase 1.

Phase 2 replaces this module with live feeds (yfinance, FRED, news RSS) behind
the same response shapes. The Pydantic models here are already the contract the
frontend consumes, so swapping the data source does not ripple into the UI.
"""
from __future__ import annotations

import random
import time
from typing import List

from pydantic import BaseModel


class TickerChip(BaseModel):
    symbol: str
    name: str
    price: float
    change_pct: float


class NewsItem(BaseModel):
    headline: str
    source: str
    ts: float


class SessionState(BaseModel):
    market: str   # NY | LDN | TYO
    label: str
    is_open: bool


# (symbol, display name, base price)
_MARKETS: list[tuple[str, str, float]] = [
    ("SPX", "S&P 500", 6045.12),
    ("NDX", "NASDAQ 100", 21600.75),
    ("EURUSD", "Euro / Dollar", 1.0842),
    ("US10Y", "US 10Y Yield", 4.21),
    ("VIX", "CBOE Volatility", 14.35),
    ("BTC", "Bitcoin", 97250.0),
]

_HEADLINES: list[str] = [
    "Fed officials signal patience on rate cuts amid sticky inflation data",
    "Chipmakers rally as AI demand outlook brightens into year-end",
    "Crude slips on surprise build in US inventories",
    "EURUSD holds range as ECB meeting minutes loom",
    "Treasury yields tick higher ahead of 10Y auction",
    "Equity futures flat as traders await payrolls print",
]
_SOURCES: list[str] = ["WIRE", "ECON", "MKTS", "FX", "RATES"]

_rng = random.Random()
# Persistent per-symbol drift so the stream looks like a coherent random walk.
_walk: dict[str, float] = {sym: 0.0 for sym, _, _ in _MARKETS}


def mock_ticker_chips() -> List[TickerChip]:
    chips: list[TickerChip] = []
    for sym, name, base in _MARKETS:
        _walk[sym] += _rng.uniform(-0.0015, 0.0015)
        change = round(_walk[sym] + _rng.uniform(-0.2, 0.2), 2)
        move = base * (change / 100.0)
        # FX / yields quote with more decimals than indexes.
        decimals = 4 if sym in ("EURUSD", "US10Y") else 2
        price = round(base + move, decimals)
        chips.append(TickerChip(symbol=sym, name=name, price=price, change_pct=change))
    return chips


def mock_news_wire(count: int = 8) -> List[NewsItem]:
    now = time.time()
    return [
        NewsItem(headline=_rng.choice(_HEADLINES), source=_rng.choice(_SOURCES), ts=now - i * 37)
        for i in range(count)
    ]


def mock_sessions() -> List[SessionState]:
    """Approximate session windows (UTC). Real exchange-calendar awareness
    (pandas_market_calendars) replaces this in Phase 2."""
    h = time.gmtime().tm_hour
    return [
        SessionState(market="NY", label="New York", is_open=13 <= h < 21),
        SessionState(market="LDN", label="London", is_open=7 <= h < 16),
        SessionState(market="TYO", label="Tokyo", is_open=0 <= h < 6),
    ]


def mock_tick() -> dict:
    """Payload pushed over the WebSocket on each interval."""
    return {"chips": [c.model_dump() for c in mock_ticker_chips()]}