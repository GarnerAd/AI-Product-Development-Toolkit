"""Research extras: technicals, relationships, filings, news and indicators.

Every test stubs the network seam (`frame_for`, `daily_closes`, `_ticker`,
`_news_request`) so nothing here depends on Alpaca or yfinance being reachable.
"""
import datetime as dt
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.services.indicators import technical as ind
from app.services.market_data import equity_research
from app.services.market_data.equity_research import filings, news, relationships, technicals


@pytest.fixture(autouse=True)
def _fresh_research_caches():
    """`filings` is TTL-cached: one test's stub payload must not leak into the next."""
    equity_research._research_cache.clear()
    equity_research._filings_cache.clear()
    yield


def _frame(close: pd.Series, spread: float = 1.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": close,
            "high": close + spread,
            "low": close - spread,
            "close": close,
            "volume": 1_000_000.0,
        },
        index=close.index,
    )


def _rising(n: int = 300, start: float = 100.0, step: float = 0.1) -> pd.Series:
    return pd.Series(start + step * np.arange(n), index=pd.bdate_range("2024-01-02", periods=n))


# --- technicals -------------------------------------------------------------


def test_technicals_reports_sma_momentum_and_range(monkeypatch: pytest.MonkeyPatch) -> None:
    close = _rising()
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: _frame(close))
    out = technicals("aapl")

    last = float(close.iloc[-1])
    assert out["symbol"] == "AAPL"
    assert out["bars"] == 300
    assert out["close"] == round(last, 2)
    assert out["sma"]["s20"] == round(float(close.tail(20).mean()), 2)
    assert out["sma"]["s50"] == round(float(close.tail(50).mean()), 2)
    assert out["sma"]["s200"] == round(float(close.tail(200).mean()), 2)
    assert out["momentum"]["m1"] == round(last / float(close.iloc[-22]) - 1.0, 4)
    assert out["momentum"]["m3"] == round(last / float(close.iloc[-64]) - 1.0, 4)
    assert out["momentum"]["m6"] == round(last / float(close.iloc[-127]) - 1.0, 4)
    assert out["momentum"]["m12"] == round(last / float(close.iloc[-253]) - 1.0, 4)
    assert out["high_52w"] == round(float(close.tail(253).max()) + 1.0, 2)
    assert out["low_52w"] == round(float(close.tail(253).min()) - 1.0, 2)
    assert out["pct_from_high"] == round(last / out["high_52w"] - 1.0, 4)
    assert out["pct_from_low"] == round(last / out["low_52w"] - 1.0, 4)
    # Strictly rising prices have no down days, so RSI is undefined, not 100.
    assert out["rsi_14"] is None
    assert out["max_drawdown_1y"] == 0.0
    assert out["as_of"] == str(close.index[-1].date())


def test_technicals_handles_oscillation(monkeypatch: pytest.MonkeyPatch) -> None:
    index = pd.bdate_range("2024-01-02", periods=300)
    close = pd.Series(100.0 + 10.0 * np.sin(np.arange(300) / 8.0), index=index)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: _frame(close, spread=2.5))
    out = technicals("MSFT")

    assert 0.0 <= out["rsi_14"] <= 100.0
    assert out["atr_14"] > 0
    assert out["atr_pct"] == pytest.approx(out["atr_14"] / out["close"], abs=1e-3)
    assert out["vol_60d"] > 0
    assert out["max_drawdown_1y"] < 0


def test_technicals_flat_series_has_no_nan(monkeypatch: pytest.MonkeyPatch) -> None:
    index = pd.bdate_range("2024-01-02", periods=300)
    close = pd.Series(100.0, index=index)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: _frame(close, spread=0.0))
    out = technicals("FLAT")

    assert out["rsi_14"] is None
    assert out["vol_60d"] == 0.0
    assert out["atr_14"] == 0.0
    assert out["max_drawdown_1y"] == 0.0
    assert all(v == 0.0 for v in out["momentum"].values())


def test_technicals_without_bars_is_an_honest_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: None)
    assert technicals("ZZZZ") == {"symbol": "ZZZZ", "error": "no bars"}


def test_technicals_guard_rejects_empty_symbol() -> None:
    out = technicals("")
    assert out["error"] == "no symbol"


def test_technicals_reports_frame_lookup_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(sym):
        raise RuntimeError("alpaca down")

    monkeypatch.setattr(equity_research, "frame_for", boom)
    out = technicals("AAPL")
    assert "alpaca down" in out["error"]


# --- relationships ----------------------------------------------------------


def _relationship_closes() -> dict[str, pd.Series]:
    index = pd.bdate_range("2024-01-02", periods=80)
    rng = np.random.default_rng(7)
    r = rng.normal(0.0, 0.01, 80)
    base = pd.Series(100.0 * np.cumprod(1.0 + r), index=index)
    return {
        "AAPL": base.rename("AAPL"),
        "MSFT": base.copy().rename("MSFT"),
        "NVDA": pd.Series(100.0 * np.cumprod(1.0 - r), index=index).rename("NVDA"),
        "XLK": base.copy().rename("XLK"),
    }


def test_relationships_ranks_correlated_peers(monkeypatch: pytest.MonkeyPatch) -> None:
    closes = _relationship_closes()
    monkeypatch.setattr(
        equity_research,
        "daily_closes",
        lambda symbols: {s: v for s, v in closes.items() if s in symbols},
    )
    out = relationships("AAPL")

    assert out["window"] == 60
    assert out["symbol"] == "AAPL"
    assert all(p["symbol"] != "AAPL" for p in out["peers"])
    by_symbol = {p["symbol"]: p for p in out["peers"]}
    assert by_symbol["MSFT"]["corr"] == pytest.approx(1.0, abs=1e-4)
    assert by_symbol["MSFT"]["kind"] == "peer"
    assert by_symbol["MSFT"]["sector"] == "Technology"
    assert by_symbol["NVDA"]["corr"] == pytest.approx(-1.0, abs=1e-4)
    assert by_symbol["XLK"]["kind"] == "sector_etf"
    assert by_symbol["XLK"]["sector"] == "Technology"
    # Strongest co-movement first, in either direction.
    corrs = [abs(p["corr"]) for p in out["peers"]]
    assert corrs == sorted(corrs, reverse=True)


def test_relationships_without_bars_is_an_honest_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "daily_closes", lambda symbols: {})
    out = relationships("AAPL")
    assert out["peers"] == []
    assert out["error"] == "no bars"


def test_relationships_guard_rejects_empty_symbol() -> None:
    out = relationships("")
    assert out["error"] == "no symbol"
    assert out["peers"] == []


# --- filings ----------------------------------------------------------------


class _FilingsTicker:
    sec_filings = [
        {
            "date": dt.date(2025, 1, 2),
            "type": "8-K",
            "title": "Current report",
            "edgarUrl": "https://www.sec.gov/x",
        }
        for _ in range(25)
    ]


def test_filings_normalises_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _FilingsTicker())
    out = filings("aapl")

    assert out["symbol"] == "AAPL"
    assert "error" not in out
    assert len(out["filings"]) == equity_research.FILINGS_LIMIT == 20
    assert out["filings"][0] == {
        "date": "2025-01-02",
        "form": "8-K",
        "title": "Current report",
        "url": "https://www.sec.gov/x",
    }


def test_filings_reports_ticker_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(sym, timeout=12.0):
        raise RuntimeError("yfinance timed out")

    monkeypatch.setattr(equity_research, "_ticker", boom)
    out = filings("AAPL")
    assert out["filings"] == []
    assert "yfinance timed out" in out["error"]


def test_filings_guard_rejects_empty_symbol() -> None:
    out = filings("")
    assert out["filings"] == []
    assert out["error"] == "no symbol"


# --- news -------------------------------------------------------------------


def _news_settings(key: str = "k", secret: str = "s") -> SimpleNamespace:
    return SimpleNamespace(alpaca_api_key=key, alpaca_secret_key=secret)


def _news_rows(n: int = 30) -> list[dict]:
    return [
        {
            "id": f"id-{i}",
            "created_at": f"2026-12-16T16:{i:02d}:38Z",
            "source": "fiscal.ai",
            "headline": f"headline {i}",
            "summary": "summary text",
            "url": "https://example.com/story",
            "symbols": ["AAPL"],
        }
        for i in range(n)
    ]


def test_news_normalises_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake(symbol: str, limit: int, headers: dict[str, str]) -> list[dict]:
        seen.update(symbol=symbol, limit=limit, headers=headers)
        return _news_rows()

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings())
    monkeypatch.setattr(equity_research, "_news_request", fake)
    out = news("aapl")

    assert out["symbol"] == "AAPL"
    assert "error" not in out
    assert len(out["news"]) == equity_research.NEWS_LIMIT == 20
    assert out["news"][0] == {
        "date": "2026-12-16T16:00:38Z",
        "source": "fiscal.ai",
        "headline": "headline 0",
        "summary": "summary text",
        "url": "https://example.com/story",
        "polarity": None,  # "headline 0" carries no bullish/bearish vocabulary
    }
    # The symbol is upper-cased before it reaches the wire, and the default
    # page size is the module cap rather than the endpoint's maximum of 50.
    assert seen["symbol"] == "AAPL"
    assert seen["limit"] == 20
    assert seen["headers"]["APCA-API-KEY-ID"] == "k"


def test_news_skips_junk_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings())
    monkeypatch.setattr(
        equity_research,
        "_news_request",
        lambda symbol, limit, headers: ["not a dict", {"headline": "real one"}],
    )
    out = news("AAPL")
    assert len(out["news"]) == 1
    assert out["news"][0]["headline"] == "real one"
    assert out["news"][0]["date"] is None


def test_news_reports_request_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(symbol: str, limit: int, headers: dict[str, str]) -> list[dict]:
        raise RuntimeError("Alpaca 429")

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings())
    monkeypatch.setattr(equity_research, "_news_request", boom)
    out = news("AAPL")
    assert out["news"] == []
    assert "Alpaca 429" in out["error"]


def test_news_without_keys_does_not_call_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args, **_kwargs):
        raise AssertionError("no request should be made without keys")

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings(key=" "))
    monkeypatch.setattr(equity_research, "_news_request", never)
    out = news("AAPL")
    assert out["news"] == []
    assert out["error"] == "Alpaca keys not configured"


def test_news_guard_rejects_empty_symbol() -> None:
    out = news("")
    assert out["news"] == []
    assert out["error"] == "no symbol"


def test_news_batch_sends_one_request_and_groups_by_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake(symbols: str, limit: int, headers: dict[str, str]) -> list[dict]:
        seen.update(symbols=symbols, limit=limit)
        return [
            {"headline": "Apple beats estimates", "symbols": ["AAPL"]},
            {"headline": "Apple and Nvidia partner on chips", "symbols": ["AAPL", "NVDA"]},
            {"headline": "Coca-Cola raises dividend", "symbols": ["KO"]},
            {"headline": "   ", "symbols": ["AAPL"]},
            "not a dict",
        ]

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings())
    monkeypatch.setattr(equity_research, "_news_request", fake)

    out = equity_research.news_batch(["aapl", "nvda"])

    assert seen["symbols"] == "AAPL,NVDA"
    assert seen["limit"] == equity_research.NEWS_BATCH_LIMIT == 50
    assert out == {
        "AAPL": ["Apple beats estimates", "Apple and Nvidia partner on chips"],
        "NVDA": ["Apple and Nvidia partner on chips"],
    }


def test_news_batch_is_silent_without_keys_or_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args, **_kwargs):
        raise AssertionError("no request should be made without keys")

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings(secret=""))
    monkeypatch.setattr(equity_research, "_news_request", never)
    assert equity_research.news_batch(["AAPL"]) == {}

    def boom(*_args, **_kwargs):
        raise RuntimeError("Alpaca 429")

    monkeypatch.setattr(equity_research, "get_settings", lambda: _news_settings())
    monkeypatch.setattr(equity_research, "_news_request", boom)
    assert equity_research.news_batch(["AAPL"]) == {}

    assert equity_research.news_batch([]) == {}


# --- indicator helpers ------------------------------------------------------


def test_atr_and_max_drawdown() -> None:
    index = pd.bdate_range("2024-01-02", periods=5)
    close = pd.Series([100.0, 105.0, 95.0, 90.0, 100.0], index=index)
    high = pd.Series([101.0, 107.0, 97.0, 92.0, 102.0], index=index)
    low = pd.Series([99.0, 103.0, 90.0, 88.0, 98.0], index=index)

    assert ind.max_drawdown(close) == pytest.approx(90.0 / 105.0 - 1.0)
    assert ind.max_drawdown(pd.Series([], dtype=float)) == 0.0

    # True ranges: [2, 7, 15, 7, 12] — the first bar has no previous close.
    atr = ind.atr(high, low, close, n=2)
    assert atr.iloc[1] == pytest.approx((2 + 7) / 2)
    assert atr.iloc[2] == pytest.approx((7 + 15) / 2)
    assert atr.iloc[4] == pytest.approx((7 + 12) / 2)
