"""The curve must not be stitched from two different days."""
from __future__ import annotations

import pandas as pd
import pytest

from app.services.market_data.provider import MarketDataProvider
from app.services.market_data.universes import CURVE_FRED
from app.services.market_data.yfinance_client import ProviderUnavailable


class _FakeFred:
    def __init__(self, data: dict[str, pd.Series], fail: tuple[str, ...] = (), enabled: bool = True):
        self.enabled = enabled
        self._data = data
        self._fail = set(fail)

    def series(self, sid: str) -> pd.Series:
        if sid in self._fail or sid not in self._data:
            raise ProviderUnavailable(f"{sid} unavailable")
        return self._data[sid]


def _values(last: float, n: int = 5, step: float = 0.01) -> pd.Series:
    index = pd.bdate_range("2026-12-04", periods=n)
    return pd.Series([last - step * (n - 1 - i) for i in range(n)], index=index)


def _fred_all(last: float = 4.5) -> _FakeFred:
    return _FakeFred({sid: _values(last) for sid in CURVE_FRED.values()})


def _provider(fred, yahoo: dict[str, pd.Series], source: str = "live", monkeypatch=None):
    provider = MarketDataProvider(fred_client=fred)
    if monkeypatch is not None:
        monkeypatch.setattr(provider, "_series", lambda tickers: (yahoo, source))
    return provider


def test_curve_prefers_fred_for_every_tenor(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(_fred_all(), {}, monkeypatch=monkeypatch)

    out = provider.sovereign()

    assert [p["tenor"] for p in out["curve"]] == ["3M", "2Y", "5Y", "7Y", "10Y", "30Y"]
    assert {p["source"] for p in out["curve"]} == {"fred"}
    assert out["mixed_sources"] is False
    assert out["as_of"] == "2026-12-10"


def test_missing_fred_series_falls_back_per_tenor(monkeypatch: pytest.MonkeyPatch) -> None:
    """FRED 500s on DGS30 in practice; the 30Y must still appear, clearly labelled."""
    provider = _provider(
        _FakeFred({sid: _values(4.5) for sid in CURVE_FRED.values()}, fail=("DGS30",)),
        {"^TYX": _values(4.3)},
        source="cached",
        monkeypatch=monkeypatch,
    )

    out = provider.sovereign()

    thirty = next(p for p in out["curve"] if p["tenor"] == "30Y")
    assert thirty["source"] == "cached"
    assert thirty["yield_pct"] == pytest.approx(4.3)
    assert out["mixed_sources"] is True
    assert "cached" in out["sources"]


def test_without_fred_only_the_yahoo_tenors_appear(monkeypatch: pytest.MonkeyPatch) -> None:
    yahoo = {sym: _values(4.0) for _, sym in [("3M", "^IRX"), ("5Y", "^FVX"), ("10Y", "^TNX"), ("30Y", "^TYX")]}
    provider = _provider(_FakeFred({}, enabled=False), yahoo, monkeypatch=monkeypatch)

    out = provider.sovereign()

    assert [p["tenor"] for p in out["curve"]] == ["3M", "5Y", "10Y", "30Y"]
    assert {p["source"] for p in out["curve"]} == {"yfinance"}


def test_change_skips_values_carried_forward() -> None:
    """A weekend carry-forward is 'no new print', not a flat session."""
    assert MarketDataProvider._change_bps([4.0, 4.1, 4.1]) == pytest.approx(10.0)
    assert MarketDataProvider._change_bps([4.1, 4.1]) is None
    assert MarketDataProvider._change_bps([4.1]) is None
    assert MarketDataProvider._change_bps([4.0, 4.1]) == pytest.approx(10.0)
