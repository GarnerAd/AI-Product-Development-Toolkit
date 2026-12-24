"""Crisis stress scenarios applied to the linear book + option delta impact."""
from __future__ import annotations

from .blackscholes import greeks
from .definitions import HOLDINGS, NAV, OPTIONS, RISK_FREE, SPOT

SCENARIOS: list[tuple[str, str, dict[str, float]]] = [
    (
        "GFC (2008)",
        "Global financial crisis: equities -40%, crude -60%, Treasuries bid, hedges rally.",
        {"SPY": -0.42, "QQQ": -0.45, "EFA": -0.50, "IWM": -0.55, "TLT": 0.08, "IEF": 0.05,
         "GLD": -0.05, "USO": -0.60, "SQQQ": 1.40},
    ),
    (
        "COVID (2020)",
        "Pandemic shock: equities -30%, crude -65%, duration rally.",
        {"SPY": -0.30, "QQQ": -0.25, "EFA": -0.32, "IWM": -0.38, "TLT": 0.22, "IEF": 0.12,
         "GLD": 0.03, "USO": -0.65, "SQQQ": 0.90},
    ),
    (
        "Taper (2013)",
        "Rates selloff: duration down, equities mildly lower.",
        {"SPY": -0.05, "QQQ": -0.04, "EFA": -0.06, "IWM": -0.07, "TLT": -0.10, "IEF": -0.07,
         "GLD": -0.02, "USO": -0.02, "SQQQ": 0.15},
    ),
    (
        "Inflation (2022)",
        "Stagflation: equities and bonds down together, commodities rally.",
        {"SPY": -0.15, "QQQ": -0.20, "EFA": -0.12, "IWM": -0.16, "TLT": -0.20, "IEF": -0.10,
         "GLD": 0.05, "USO": 0.30, "SQQQ": 0.45},
    ),
]


def _option_delta_pnl(shock_spy: float) -> float:
    total = 0.0
    for option in OPTIONS:
        g = greeks(option.kind, SPOT["SPY"], option.strike, option.tenor_days / 365.0, RISK_FREE, option.implied_vol)
        total += option.side * option.contracts * 100.0 * g["delta"] * SPOT["SPY"] * shock_spy
    return total


def evaluate() -> list[dict]:
    positions = {h.symbol: h.market_value for h in HOLDINGS}
    result: list[dict] = []
    for name, description, shocks in SCENARIOS:
        pnl = 0.0
        for symbol, mv in positions.items():
            pnl += mv * shocks.get(symbol, 0.0)
        pnl += _option_delta_pnl(shocks.get("SPY", 0.0))
        result.append({
            "name": name,
            "description": description,
            "pnl": round(pnl, 2),
            "pnl_pct": round(pnl / NAV, 4),
        })
    return result