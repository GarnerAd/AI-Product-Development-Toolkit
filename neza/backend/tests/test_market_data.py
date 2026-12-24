"""Unit tests for the market-data computation helpers (offline, deterministic).

These test the pure functions in `provider.py` that both the live and the
synthetic-fallback paths share, so no network access is required.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.schemas.market import Timeframe
from app.services.market_data.provider import MarketDataProvider, bps_change, pct_change, risk_pulse
from app.services.market_data.universes import COMMODITIES, CRYPTO, FX, INDICES, REGIONS


def _series(values: list[float], start: str = "2024-01-01") -> pd.Series:
    index = pd.bdate_range(start=start, periods=len(values))
    return pd.Series(values, index=index)


def test_pct_change_1d() -> None:
    s = _series([100.0, 101.0, 103.0])
    assert pct_change(s, Timeframe.D1) == pytest.approx((103.0 / 101.0 - 1.0) * 100.0, abs=1e-3)


def test_pct_change_1w() -> None:
    s = _series([100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0])
    # 1W compares last close vs close 5 sessions earlier.
    assert pct_change(s, Timeframe.W1) == pytest.approx((106.0 / 101.0 - 1.0) * 100.0, abs=1e-3)


def test_pct_change_ytd_respects_year_boundary() -> None:
    index = pd.DatetimeIndex(["2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03"])
    s = pd.Series([100.0, 102.0, 102.0, 108.0], index=index)
    # YTD reference is the first close of the current (2025) year.
    assert pct_change(s, Timeframe.YTD) == pytest.approx((108.0 / 102.0 - 1.0) * 100.0, abs=1e-3)


def test_bps_change() -> None:
    s = _series([4.0, 4.10, 4.25])
    assert bps_change(s, Timeframe.D1) == pytest.approx(15.0)


def test_pct_change_insufficient_history() -> None:
    assert pct_change(_series([100.0]), Timeframe.D1) is None


def test_risk_pulse_within_bounds() -> None:
    n = 120
    index = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=n)
    rng = np.random.default_rng(0)
    equity = pd.Series(100.0 * np.cumprod(1 + rng.normal(0.001, 0.01, n)), index=index)
    vix = pd.Series(15.0 * np.exp(np.cumsum(rng.normal(0, 0.2, n))), index=index)
    yld = pd.Series(4.0 + np.cumsum(rng.normal(0, 0.05, n)), index=index)

    score, regime, sparkline = risk_pulse(equity, vix, yld)

    assert 0.0 <= score <= 100.0
    assert regime in {"Risk-On", "Neutral", "Risk-Off"}
    assert len(sparkline) >= 1
    assert all(0.0 <= v <= 100.0 for v in sparkline)


def test_overview_includes_expanded_market_universes_and_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = MarketDataProvider()
    symbols = (
        [instrument for _, _, instrument in REGIONS]
        + [symbol for symbol, _, _ in INDICES]
        + [symbol for _, symbol in FX]
        + [symbol for symbol, _ in COMMODITIES]
        + [symbol for symbol, _ in CRYPTO]
    )
    closes = {symbol: _series([100.0, 101.0, 102.0]) for symbol in symbols}
    monkeypatch.setattr(provider, "_series", lambda _: (closes, "fallback"))

    overview = provider.overview(Timeframe.D1)

    assert len(overview.indices) == len(INDICES)
    assert len(overview.fx) == len(FX)
    assert len(overview.commodities) == len(COMMODITIES)
    assert len(overview.crypto) == len(CRYPTO)
    assert [quote.symbol for quote in overview.crypto] == [symbol for symbol, _ in CRYPTO]


def test_series_replays_cached_snapshot_when_provider_fails(monkeypatch, tmp_path) -> None:
    """A throttled provider must replay real prices, not fabricate them."""
    from app.services.market_data import provider as provider_module
    from app.services.market_data.yfinance_client import ProviderUnavailable

    snapshot = tmp_path / "closes.json"
    monkeypatch.setattr(provider_module, "_SNAPSHOT_PATH", snapshot)
    frame = _series([100.0, 101.0, 102.0])

    live_provider = MarketDataProvider()
    monkeypatch.setattr(live_provider.yf, "closes", lambda *args, **kwargs: {"SPY": frame})
    _, source = live_provider._series(["SPY"])
    assert source == "live"
    assert snapshot.exists()

    offline_provider = MarketDataProvider()

    def _fail(*args, **kwargs):
        raise ProviderUnavailable("throttled by provider")

    monkeypatch.setattr(offline_provider.yf, "closes", _fail)
    cached, source = offline_provider._series(["SPY"])

    assert source == "cached"
    assert float(cached["SPY"].iloc[-1]) == pytest.approx(102.0)


def test_series_reports_fallback_when_nothing_is_cached(monkeypatch, tmp_path) -> None:
    from app.services.market_data import provider as provider_module
    from app.services.market_data.yfinance_client import ProviderUnavailable

    monkeypatch.setattr(provider_module, "_SNAPSHOT_PATH", tmp_path / "missing.json")
    provider = MarketDataProvider()
    monkeypatch.setattr(
        provider.yf, "closes", lambda *args, **kwargs: (_ for _ in ()).throw(ProviderUnavailable("offline"))
    )

    series, source = provider._series(["SPY"])

    assert source == "fallback"
    assert len(series["SPY"]) >= 2