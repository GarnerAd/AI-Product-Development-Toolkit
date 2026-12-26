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


def test_closes_ttl_is_hours_for_live_and_minutes_for_degraded() -> None:
    """Daily bars gain one row per session; a throttled answer must retry soon."""
    from app.services.market_data import provider as provider_module

    assert provider_module.closes_ttl("live") >= 6 * 3600.0
    assert provider_module.closes_ttl("cached") <= 300.0
    assert provider_module.closes_ttl("fallback") <= 300.0


def test_live_closes_are_kept_for_hours_but_a_throttled_answer_retries_soon(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from types import SimpleNamespace

    from app.services.market_data import cache as cache_module
    from app.services.market_data import provider as provider_module
    from app.services.market_data.yfinance_client import ProviderUnavailable

    clock = {"t": 1_000.0}
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(monotonic=lambda: clock["t"]))
    monkeypatch.setattr(provider_module, "_SNAPSHOT_PATH", tmp_path / "closes.json")
    frame = _series([100.0, 101.0, 102.0])

    live = MarketDataProvider()
    live_calls = {"n": 0}

    def live_closes(*args, **kwargs):
        live_calls["n"] += 1
        return {"SPY": frame}

    monkeypatch.setattr(live.yf, "closes", live_closes)

    assert live._series(["SPY"])[1] == "live"
    clock["t"] += 3600.0  # an hour later, same session: no refetch
    assert live._series(["SPY"])[1] == "live"
    assert live_calls["n"] == 1

    offline = MarketDataProvider()
    offline_calls = {"n": 0}

    def offline_closes(*args, **kwargs):
        offline_calls["n"] += 1
        raise ProviderUnavailable("yfinance cooling down after a Yahoo rate limit")

    monkeypatch.setattr(offline.yf, "closes", offline_closes)

    assert offline._series(["SPY"])[1] == "cached"
    clock["t"] += provider_module.DEGRADED_TTL + 1.0
    offline._series(["SPY"])
    assert offline_calls["n"] == 2, "a throttled answer is retried within minutes"


def test_ttl_cache_keeps_each_entry_until_its_own_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.services.market_data import cache as cache_module

    clock = {"t": 500.0}
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(monotonic=lambda: clock["t"]))
    cache = cache_module.TTLCache(default_ttl=60.0)
    cache.set("short", 1, ttl=10.0)
    cache.set("long", 2, ttl=3600.0)

    clock["t"] += 11.0
    assert cache.get("short") is None
    assert cache.get("long") == 2

    clock["t"] += 3600.0
    assert cache.get("long") is None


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