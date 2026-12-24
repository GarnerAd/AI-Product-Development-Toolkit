"""The pulse score, its regime buckets, the 5-day smoothing, and the drivers."""
from __future__ import annotations

import pandas as pd
import pytest

from app.schemas.market import Timeframe
from app.services.market_data import fallback
from app.services.market_data.metrics import (
    pulse_components,
    regime_for,
    risk_pulse,
    smoothed_score,
)
from app.services.market_data.provider import MarketDataProvider
from app.services.market_data.universes import COMMODITIES, CRYPTO, CURVE, FX, INDICES, REGIONS


def _five_flat_then(base: float, last: float) -> pd.Series:
    """Five flat sessions and one move: the daily change is defined and there
    are enough rows for the pulse to compute."""
    return pd.Series([base] * 5 + [last], dtype="float64")


def test_regime_buckets_at_the_documented_boundaries() -> None:
    # Both boundaries are inclusive, matching the original inline thresholds.
    assert regime_for(60.0) == "Risk-On"
    assert regime_for(59.9) == "Neutral"
    assert regime_for(40.1) == "Neutral"
    assert regime_for(40.0) == "Risk-Off"
    assert regime_for(39.9) == "Risk-Off"
    assert regime_for(None) is None


def test_smoothed_score_averages_the_last_five_only() -> None:
    # The 0s are older than the window and must not drag the mean down.
    assert smoothed_score([0, 0, 0, 0, 0, 10, 20, 30, 40, 50]) == pytest.approx(30.0)


def test_smoothed_score_handles_short_and_empty_series() -> None:
    assert smoothed_score([10.0, 20.0]) == pytest.approx(15.0)
    assert smoothed_score([]) is None


def test_pulse_components_are_the_three_saturating_terms() -> None:
    # Equities +1%, VIX +3, 10y +10bp: every term is pinned at its cap (+25,
    # -25, -10), so the score is exactly 50 plus the sum of the components.
    eq = _five_flat_then(100.0, 101.0)
    vix = _five_flat_then(20.0, 23.0)
    yld = _five_flat_then(4.0, 4.10)

    parts = pulse_components(eq, vix, yld)

    assert parts == {"equity": 25.0, "volatility": -25.0, "yields": -10.0}
    score, _, _ = risk_pulse(eq, vix, yld)
    assert score == pytest.approx(50.0 + sum(parts.values()))


def test_pulse_components_scale_with_partial_moves() -> None:
    # Half-sized moves take half the weight: +0.5% -> +12.5, VIX -1.5 -> +12.5,
    # a 5bp yield rise -> -5.0. This is the case the card shows most often.
    eq = _five_flat_then(100.0, 100.5)
    vix = _five_flat_then(20.0, 18.5)
    yld = _five_flat_then(4.0, 4.05)

    assert pulse_components(eq, vix, yld) == {
        "equity": 12.5,
        "volatility": 12.5,
        "yields": -5.0,
    }


def test_pulse_components_are_absent_when_history_is_too_short() -> None:
    # The same 5-row guard as risk_pulse: no score was computed from these
    # inputs, so the card must not attribute a fallback 50 to them either.
    short = pd.Series([100.0, 100.0, 101.0], dtype="float64")
    assert pulse_components(short, short, short) is None
    assert risk_pulse(short, short, short)[1] == "Neutral"


def test_overview_carries_the_smoothed_pulse(monkeypatch: pytest.MonkeyPatch) -> None:
    """The card needs both reads from one payload; assert the wiring, not just the maths."""
    provider = MarketDataProvider()
    symbols = (
        [inst for _, _, inst in REGIONS]
        + [sym for sym, _, _ in INDICES]
        + [sym for _, sym in FX]
        + [sym for sym, _ in COMMODITIES]
        + [sym for sym, _ in CRYPTO]
        + [sym for _, sym in CURVE]
    )
    series = {symbol: fallback.synthetic_close(symbol) for symbol in symbols}
    monkeypatch.setattr(provider, "_series", lambda tickers: (series, "fallback"))

    pulse = provider.overview(Timeframe.D1).pulse

    assert pulse.score_5d is not None
    assert pulse.score_5d == pytest.approx(round(sum(pulse.sparkline[-5:]) / 5, 1))
    assert pulse.regime_5d == regime_for(pulse.score_5d)
    # The breakdown travels on the same payload so the card never needs a
    # second request to explain the score.
    assert pulse.components is not None
    assert -25.0 <= pulse.components.equity <= 25.0
    assert -25.0 <= pulse.components.volatility <= 25.0
    assert -10.0 <= pulse.components.yields <= 10.0
