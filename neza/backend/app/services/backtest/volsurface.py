"""Parametric implied-volatility surface (smile + mild term structure).

Real option chains are not wired yet, so this produces a deterministic,
internally consistent smile from the asset's realized volatility. It is a model,
not quoted data, and is labelled as such in the UI.
"""
from __future__ import annotations

import math

import numpy as np


def vol_surface(
    close: np.ndarray,
    tenors_days: tuple[int, ...] = (30, 60, 90, 180, 365),
    skew: float = -0.5,
    curvature: float = 3.0,
    n_moneyness: int = 9,
) -> dict:
    x = np.asarray(close, dtype=float)
    returns = np.diff(x) / x[:-1]
    atm = float(returns.std(ddof=1) * math.sqrt(252)) if returns.size > 1 else 0.2

    moneyness = [round(float(m), 4) for m in np.linspace(0.80, 1.20, n_moneyness)]
    surface: list[list[float]] = []
    for tenor_days in tenors_days:
        t_years = tenor_days / 365.0
        row: list[float] = []
        for m in moneyness:
            logm = math.log(m)
            iv = atm * (1.0 + 0.08 * math.sqrt(t_years)) * (1.0 + skew * logm + curvature * logm * logm)
            row.append(round(max(0.01, iv), 4))
        surface.append(row)
    return {
        "atm_vol": round(atm, 4),
        "tenors_days": list(tenors_days),
        "moneyness": moneyness,
        "surface": surface,
    }