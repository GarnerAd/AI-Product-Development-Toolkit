"""Black-Scholes greeks (erf-based, no scipy)."""
from __future__ import annotations

import math


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def greeks(kind: str, s: float, k: float, t: float, r: float, sigma: float) -> dict:
    """Return per-share {delta, gamma, vega, theta}. Vega is per 1 vol point;
    theta is per day (negative for a long position)."""
    if t <= 0 or sigma <= 0 or s <= 0:
        return {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    pdf = norm_pdf(d1)

    gamma = pdf / (s * sigma * sqrt_t)
    vega = s * pdf * sqrt_t / 100.0  # per 1 vol point
    if kind == "call":
        delta = norm_cdf(d1)
        theta = (-s * pdf * sigma / (2.0 * sqrt_t) - r * k * math.exp(-r * t) * norm_cdf(d2)) / 365.0
    else:
        delta = norm_cdf(d1) - 1.0
        theta = (-s * pdf * sigma / (2.0 * sqrt_t) + r * k * math.exp(-r * t) * norm_cdf(-d2)) / 365.0
    return {"delta": delta, "gamma": gamma, "vega": vega, "theta": theta}