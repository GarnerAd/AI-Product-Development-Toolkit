"""Tests that the agent universe prefers real bars and falls back safely."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.services import universe


def _fake(start: float, end: float, periods: int = 120, name: str = "X") -> pd.Series:
    index = pd.bdate_range("2026-01-01", periods=periods)
    return pd.Series(np.linspace(start, end, periods), index=index, name=name)


def _real(monkeypatch: pytest.MonkeyPatch, enabled: bool, series: dict[str, pd.Series]) -> None:
    monkeypatch.setattr(universe, "real_bars_enabled", lambda: enabled)
    monkeypatch.setattr(universe, "closes_for", lambda symbol: series.get(symbol))


def test_close_series_uses_real_bars_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _real(monkeypatch, True, {"AAPL": _fake(100.0, 200.0, name="AAPL")})

    out = universe.close_series("AAPL")

    assert float(out.iloc[-1]) == pytest.approx(200.0)
    assert out.name == "AAPL"


def test_broker_crypto_symbol_resolves_to_real_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpaca reports "ETHUSD"; bars need "ETH/USD". A silent miss is expensive.

    Without the fallback lookup the synthetic random walk is returned instead,
    so a ticket priced at ~142 rather than ~1472 is sized ten times too large.
    """
    _real(monkeypatch, True, {"ETH/USD": _fake(1400.0, 1472.25, name="ETH/USD")})

    out = universe.close_series("ETHUSD")

    assert float(out.iloc[-1]) == pytest.approx(1472.25)
    # Not the synthetic series, which is always seeded at _HISTORY points.
    assert len(out) == 120


def test_unknown_symbol_still_falls_back_to_synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    _real(monkeypatch, True, {})

    out = universe.close_series("ETHUSD")

    assert len(out) == universe._HISTORY


def test_close_series_falls_back_to_synthetic_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _real(monkeypatch, False, {"AAPL": _fake(100.0, 200.0)})

    out = universe.close_series("AAPL")

    assert len(out) == universe._HISTORY


def test_provider_failure_falls_back_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(universe, "real_bars_enabled", lambda: True)

    def _boom(symbol: str):
        raise RuntimeError("provider down")

    monkeypatch.setattr(universe, "closes_for", _boom)

    assert len(universe.close_series("AAPL")) == universe._HISTORY


def test_crypto_pairs_are_in_the_tradable_universe() -> None:
    symbols = [sym for sym, _ in universe.TRADABLE]

    assert "BTC/USD" in symbols
    assert universe.SECTOR_ETFS["Technology"] == "XLK"
    # Crypto is its own sector so exposure limits group it apart from equities.
    assert dict(universe.TRADABLE)["BTC/USD"] == "Crypto"


def test_macro_proxy_etfs_are_tradable_and_grouped_by_sleeve() -> None:
    """Indices, FX and commodities the dashboard shows are traded through the
    funds that track them — the spot symbols 404 at the broker."""
    tradable = dict(universe.TRADABLE)

    assert tradable["SPY"] == "Indices"
    assert tradable["GLD"] == "Commodities"
    assert tradable["UUP"] == "FX"
    assert tradable["EWJ"] == "Region"
    # Each sleeve is one exposure bucket: correlated funds cannot read as
    # independent positions.
    assert {tradable[s] for s in ("GLD", "SLV", "USO", "UNG", "DBC", "DBA")} == {"Commodities"}
    assert {tradable[s] for s in ("UUP", "FXE", "FXY", "FXB", "FXF", "FXA", "FXC")} == {"FX"}
    assert {"ADA/USD", "DOGE/USD", "AVAX/USD"} <= set(tradable)
    assert all(tradable[s] == "Crypto" for s in ("ADA/USD", "DOGE/USD", "AVAX/USD"))

    symbols = [sym for sym, _ in universe.TRADABLE]
    assert len(symbols) == len(set(symbols))
    assert not any(sym.startswith("^") or sym.endswith("=F") for sym in symbols)
    assert not any(sym.endswith("=X") for sym in symbols)



def test_internal_benchmark_keys_never_hit_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(universe, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(universe, "closes_for", lambda symbol: calls.append(symbol) or None)

    universe.returns_series("SPX_MARKET")

    assert calls == [], "internal keys are not instruments"


def test_returns_series_derives_from_real_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    _real(monkeypatch, True, {"BTC/USD": _fake(100.0, 200.0, name="BTC/USD")})

    returns = universe.returns_series("BTC/USD")

    assert len(returns) == 119  # one observation lost to pct_change
    assert returns.mean() > 0