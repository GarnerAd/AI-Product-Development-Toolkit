"""HMM regime detection via hmmlearn (with a deterministic fallback)."""
from __future__ import annotations

import numpy as np

try:  # hmmlearn pulls scipy + scikit-learn; fall back to a simple heuristic if absent.
    from hmmlearn.hmm import GaussianHMM

    _HAS_HMM = True
except Exception:  # noqa: BLE001
    _HAS_HMM = False


def detect_regime(returns: np.ndarray, n_states: int = 2) -> dict:
    """Classify the latest regime from a daily return series.

    Returns {current_state, risk_on, trending, vol, vol_level, n_states}.
    States are ordered by mean return (higher state = more bullish/risk-on).
    """
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    regime = _simple_regime(r)

    if _HAS_HMM and r.size >= 40:
        try:
            model = GaussianHMM(n_components=n_states, covariance_type="full", n_iter=100, random_state=0)
            model.fit(r.reshape(-1, 1))
            states = model.predict(r.reshape(-1, 1))
            means = model.means_.ravel()
            order = np.argsort(means)
            relabel = {int(order[i]): i for i in range(n_states)}
            relabeled = np.array([relabel[int(s)] for s in states])
            current = int(relabeled[-1])
            regime["current_state"] = current
            regime["risk_on"] = round(current / (n_states - 1), 4) if n_states > 1 else 0.5
            regime["n_states"] = n_states
            regime["states"] = relabeled[-60:].tolist()
        except Exception:  # noqa: BLE001 — never let regime fitting break the loop
            pass
    return regime


def _simple_regime(returns: np.ndarray) -> dict:
    vol = float(np.std(returns, ddof=1) * np.sqrt(252))
    mean = float(np.mean(returns))
    if vol < 0.10:
        vol_level = "low"
    elif vol > 0.25:
        vol_level = "high"
    else:
        vol_level = "moderate"
    # Autocorrelation → trending (positive) vs ranging/mean-reverting (negative).
    ac = _autocorr(returns)
    trending = float(0.5 + 0.5 * np.clip(ac * 8.0, -1.0, 1.0))
    risk_on = float(np.clip(0.5 + mean * 60.0, 0.0, 1.0))
    return {
        "current_state": 1 if mean > 0 else 0,
        "risk_on": round(risk_on, 4),
        "trending": round(trending, 4),
        "vol": round(vol, 4),
        "vol_level": vol_level,
        "n_states": 2,
    }


def _autocorr(r: np.ndarray) -> float:
    if r.size < 2:
        return 0.0
    x = r[:-1]
    y = r[1:]
    denom = float(np.std(x, ddof=1) * np.std(y, ddof=1))
    if denom == 0:
        return 0.0
    return float(np.corrcoef(x, y)[0, 1])