"""Pure computation helpers for market data (offline-testable).

Both the live path and the synthetic-fallback path call these functions, so a
unit test against this module covers the logic that actually produces the
numbers shown in the UI.
"""
from __future__ import annotations

import pandas as pd

from ...schemas.market import Timeframe

_LOOKBACK_DAYS = {Timeframe.W1: 5, Timeframe.M1: 21, Timeframe.Y1: 252}


def _prev_value(series: pd.Series, timeframe: Timeframe) -> float | None:
    """The reference close for a timeframe's change computation."""
    s = series.dropna()
    if len(s) < 2:
        return None
    if timeframe == Timeframe.D1:
        return float(s.iloc[-2])
    if timeframe == Timeframe.YTD:
        year = s.index[-1].year
        same_year = s[s.index.year == year]
        return float(same_year.iloc[0] if len(same_year) else s.iloc[0])
    lookback = _LOOKBACK_DAYS[timeframe]
    if len(s) > lookback:
        return float(s.iloc[-lookback - 1])
    return float(s.iloc[0])


def pct_change(series: pd.Series, timeframe: Timeframe) -> float | None:
    """% change over the timeframe, or None when there is too little history."""
    s = series.dropna()
    if len(s) < 2:
        return None
    prev = _prev_value(s, timeframe)
    last = float(s.iloc[-1])
    if not prev:
        return None
    return round((last / prev - 1.0) * 100.0, 3)


def bps_change(series: pd.Series, timeframe: Timeframe) -> float | None:
    """Absolute change in basis points (for yield levels)."""
    prev = _prev_value(series, timeframe)
    if prev is None:
        return None
    return round((float(series.dropna().iloc[-1]) - prev) * 100.0, 2)


# Where the daily pulse score flips regime. Kept here so the daily score and
# any smoothed read of it agree by construction.
RISK_ON_THRESHOLD = 60.0
RISK_OFF_THRESHOLD = 40.0


def regime_for(score: float | None) -> str | None:
    """Bucket a 0-100 risk score into a regime label."""
    if score is None:
        return None
    if score >= RISK_ON_THRESHOLD:
        return "Risk-On"
    if score <= RISK_OFF_THRESHOLD:
        return "Risk-Off"
    return "Neutral"


def smoothed_score(sparkline: list[float], window: int = 5) -> float | None:
    """Mean of the most recent daily scores.

    Each daily score saturates on a single session — a 3-point VIX drop pins
    that term to its maximum — so the headline flips regime on one print. The
    average is the calmer read of the same data.
    """
    tail = sparkline[-window:]
    if not tail:
        return None
    return round(sum(tail) / len(tail), 1)


# Fewer aligned sessions than this and the score is not computed at all — both
# the daily read and the component breakdown fall back together.
_MIN_PULSE_ROWS = 5


def _pulse_frame(equity: pd.Series, vix: pd.Series, yld: pd.Series) -> pd.DataFrame:
    """The three inputs aligned on common dates."""
    return pd.concat(
        [equity.rename("eq"), vix.rename("vix"), yld.rename("yld")], axis=1
    ).dropna()


def _pulse_terms(
    frame: pd.DataFrame,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Row-by-row point contributions to the pulse score.

    Each term saturates on a single session: a 1% S&P move pins equity momentum
    at ±25, a 3-point VIX jump pins volatility at ∓25, a 10bp yield move pins
    yields at ∓10. Kept separate so the score can be attributed to its inputs.
    """
    eq_term = 25.0 * (frame["eq"].pct_change() / 0.01).clip(-1.0, 1.0)
    vix_term = -25.0 * (frame["vix"].diff() / 3.0).clip(-1.0, 1.0)
    yld_term = -10.0 * (frame["yld"].diff() * 100.0 / 10.0).clip(-1.0, 1.0)
    return eq_term, vix_term, yld_term


def risk_pulse(
    equity: pd.Series,
    vix: pd.Series,
    yld: pd.Series,
) -> tuple[float, str, list[float]]:
    """Risk-on score (0-100) from equity momentum, vol regime and yield drift.

    Higher = risk-on. VIX spikes and rising yields drag the score down.
    """
    frame = _pulse_frame(equity, vix, yld)
    if len(frame) < _MIN_PULSE_ROWS:
        return 50.0, "Neutral", [50.0] * 30

    eq_term, vix_term, yld_term = _pulse_terms(frame)
    score = (50.0 + eq_term + vix_term + yld_term).clip(0.0, 100.0)

    tail = score.dropna().tail(60)
    latest = float(tail.iloc[-1]) if len(tail) else 50.0
    regime = regime_for(latest) or "Neutral"
    sparkline = [round(float(x), 1) for x in tail] or [50.0]
    return latest, regime, sparkline


def pulse_components(
    equity: pd.Series,
    vix: pd.Series,
    yld: pd.Series,
) -> dict[str, float] | None:
    """Latest contribution of each input to the daily score, in points.

    ``score ~= 50 + equity + volatility + yields`` before the 0-100 clip, so the
    UI can show which input is dragging rather than a bare number. None when
    there is too little history to score at all (same guard as ``risk_pulse``),
    so a card never explains a neutral fallback that was never computed.
    """
    frame = _pulse_frame(equity, vix, yld)
    if len(frame) < _MIN_PULSE_ROWS:
        return None
    eq_term, vix_term, yld_term = _pulse_terms(frame)
    return {
        "equity": round(float(eq_term.iloc[-1]), 1),
        "volatility": round(float(vix_term.iloc[-1]), 1),
        "yields": round(float(yld_term.iloc[-1]), 1),
    }