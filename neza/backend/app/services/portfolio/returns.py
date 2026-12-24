"""Deterministic joint return generation via a one-factor model.

Returns a DataFrame of daily returns for every linear holding plus a `MARKET`
factor column. The market column is used to reconstruct each holding's beta
component for Brinson–Fachler attribution.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .definitions import HOLDINGS

_SEED = 12345
N_DAYS = 504


def generate_returns(n: int = N_DAYS) -> pd.DataFrame:
    rng = np.random.default_rng(_SEED)
    market = rng.normal(0.0004, 0.011, n)
    columns: dict[str, np.ndarray] = {"MARKET": market}
    for h in HOLDINGS:
        idio = rng.normal(0.0, h.idio_vol, n)
        columns[h.symbol] = h.beta * market + idio
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    return pd.DataFrame(columns, index=index)