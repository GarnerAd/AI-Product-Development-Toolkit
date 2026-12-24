"""Brinson–Fachler performance attribution, per holding, in basis points."""
from __future__ import annotations

import pandas as pd

from .definitions import BENCH_WEIGHTS, HOLDINGS, NAV


def brinson_fachler(returns: pd.DataFrame, lookback: int = 252) -> list[dict]:
    window = returns.iloc[-lookback:]
    market = window["MARKET"]

    # Portfolio period return per holding (includes idiosyncratic component).
    r_p = {h.symbol: float((1.0 + window[h.symbol]).prod() - 1.0) for h in HOLDINGS}
    # Benchmark period return per holding = systematic (beta) component only.
    r_b = {h.symbol: float((1.0 + h.beta * market).prod() - 1.0) for h in HOLDINGS}

    # Policy benchmark total return.
    r_bench = sum(BENCH_WEIGHTS.get(h.symbol, 0.0) * r_b[h.symbol] for h in HOLDINGS)

    items: list[dict] = []
    for h in HOLDINGS:
        w_p = h.market_value / NAV
        w_b = BENCH_WEIGHTS.get(h.symbol, 0.0)
        rpi, rbi = r_p[h.symbol], r_b[h.symbol]

        allocation = (w_p - w_b) * (rbi - r_bench)
        selection = w_b * (rpi - rbi)
        interaction = (w_p - w_b) * (rpi - rbi)

        items.append({
            "symbol": h.symbol,
            "sleeve": h.sleeve,
            "allocation_bps": round(allocation * 1e4, 2),
            "selection_bps": round(selection * 1e4, 2),
            "interaction_bps": round(interaction * 1e4, 2),
            "total_bps": round((allocation + selection + interaction) * 1e4, 2),
        })
    return items