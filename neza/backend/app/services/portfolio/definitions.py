"""Portfolio definitions — a deterministic demo book.

This is the reference portfolio the PORT screen analyses. It is fixed and
seeded so every number (NAV, VaR, attribution, greeks) is reproducible.
"""
from __future__ import annotations

from dataclasses import dataclass

NAV = 1_000_000.0
SPOT = {"SPY": 600.0}
RISK_FREE = 0.04


@dataclass(frozen=True)
class LinearHolding:
    symbol: str
    sleeve: str
    market_value: float  # signed: negative = short
    beta: float          # factor loading on the market
    idio_vol: float      # idiosyncratic daily vol


HOLDINGS: list[LinearHolding] = [
    LinearHolding("SPY", "Equities", 250_000.0, 1.00, 0.002),
    LinearHolding("QQQ", "Equities", 120_000.0, 1.10, 0.005),
    LinearHolding("EFA", "Equities", 80_000.0, 0.85, 0.006),
    LinearHolding("IWM", "Equities", -40_000.0, 1.20, 0.008),
    LinearHolding("TLT", "Rates", 100_000.0, -0.10, 0.004),
    LinearHolding("IEF", "Rates", 60_000.0, -0.05, 0.002),
    LinearHolding("GLD", "Commodities", 70_000.0, 0.20, 0.004),
    LinearHolding("USO", "Commodities", 30_000.0, 0.40, 0.012),
    LinearHolding("SQQQ", "Hedges", 20_000.0, -3.00, 0.015),
]

# Policy benchmark weights (per holding); the remainder is cash.
BENCH_WEIGHTS: dict[str, float] = {
    "SPY": 0.38, "QQQ": 0.10, "EFA": 0.12, "IWM": 0.06,
    "TLT": 0.16, "IEF": 0.08, "GLD": 0.05, "USO": 0.02, "SQQQ": 0.0,
}


@dataclass(frozen=True)
class OptionPosition:
    symbol: str
    kind: str      # "call" | "put"
    side: int      # +1 long, -1 short
    contracts: int
    strike: float
    tenor_days: float
    implied_vol: float


OPTIONS: list[OptionPosition] = [
    OptionPosition("SPY", "put", +1, 10, 560.0, 45.0, 0.18),
    OptionPosition("SPY", "call", -1, 5, 650.0, 45.0, 0.16),
]


SLEEVES: list[str] = ["Equities", "Rates", "Commodities", "Hedges"]