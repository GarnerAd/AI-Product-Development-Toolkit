"""Equity research: the guard fails clean without a network call."""
import datetime as dt
from types import SimpleNamespace

import pandas as pd
import pytest

from app.services.market_data import equity_research, yahoo_throttle
from app.services.market_data.equity_research import research

# Captured before any fixture patches it; the disk round-trip test restores it.
_real_save = equity_research._save_stale_to_disk


@pytest.fixture(autouse=True)
def _fresh_research_caches(monkeypatch: pytest.MonkeyPatch):
    """`research`/`filings` are TTL-cached; every test starts from a cold cache."""
    equity_research._research_cache.clear()
    equity_research._filings_cache.clear()
    equity_research._stale.clear()
    yahoo_throttle.reset()  # the gate is shared with the market-data batches
    equity_research._last_yf_call = 0.0
    equity_research._last_stale_save = 0.0
    # The live backend's on-disk stale cache is none of the tests' business.
    monkeypatch.setattr(equity_research, "_save_stale_to_disk", lambda: None)
    yield


def _alpaca_settings(key: str = "k", secret: str = "s") -> SimpleNamespace:
    return SimpleNamespace(
        alpaca_api_key=key,
        alpaca_secret_key=secret,
        alpaca_bars_feed="sip",
        alpaca_market_data_feed="iex",
    )


def test_research_guard_rejects_empty_symbol() -> None:
    out = research("")
    assert "error" in out
    assert out["symbol"] == ""
    assert out["error"] == "no symbol"


class _FastInfo:
    last_price = 101.5
    previous_close = 100.0
    open = 100.5
    day_high = 102.0
    day_low = 99.5
    last_volume = 123_456
    market_cap = 2_500_000_000_000
    year_high = 120.0
    year_low = 80.0
    currency = "USD"


class _StubTicker:
    fast_info = _FastInfo()
    info = {
        "longName": "Apple Inc.",
        "trailingPE": 28.123,
        "priceToSalesTrailing12Months": 7.25,
        "enterpriseToEbitda": 21.4,
        "totalRevenue": 400_000_000_000,
        "grossMargins": 0.4621,
        "operatingMargins": 0.31,
        "ebitda": 130_000_000_000,
        "freeCashflow": 108_000_000_000,
        "totalDebt": 111_000_000_000,
        "totalCash": 61_000_000_000,
        "debtToEquity": 154.0,
        "currentRatio": 0.98,
        "trailingEps": 6.43,
        "forwardEps": 7.1,
        "bookValue": 4.25,
        "revenuePerShare": 26.1,
        "sector": "Technology",
        "industry": "Consumer Electronics",
        "fullTimeEmployees": 164_000,
        "country": "United States",
        "website": "https://www.apple.com",
    }


def test_research_maps_profile_financials_and_extra_valuation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _StubTicker())
    out = research("aapl")

    assert out["symbol"] == "AAPL"
    assert out["profile"] == {
        "sector": "Technology",
        "industry": "Consumer Electronics",
        "employees": 164_000,
        "country": "United States",
        "website": "https://www.apple.com",
    }
    fin = out["financials"]
    assert fin["revenue"] == 400_000_000_000
    assert fin["gross_margins"] == 0.4621
    assert fin["operating_margins"] == 0.31
    assert fin["debt_to_equity"] == 154.0
    assert fin["current_ratio"] == 0.98
    assert fin["trailing_eps"] == 6.43
    assert fin["forward_eps"] == 7.1
    assert fin["book_value"] == 4.25
    assert fin["revenue_per_share"] == 26.1
    assert out["valuation"]["price_to_sales"] == 7.25
    assert out["valuation"]["ev_ebitda"] == 21.4


def test_a_successful_info_call_ends_the_rate_limit_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`info` answering means Yahoo has forgiven the IP: back to base window."""
    yahoo_throttle.mark_rate_limited(RuntimeError("YFRateLimitError: Too Many Requests"))
    yahoo_throttle._cooldown_until = 0.0  # the window ran out
    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _StubTicker())

    out = research("AAPL")

    assert out["source"] == "yfinance"
    assert not yahoo_throttle.needs_probe()
    yahoo_throttle.mark_rate_limited(RuntimeError("YFRateLimitError: Too Many Requests"))
    assert yahoo_throttle.remaining() == pytest.approx(
        yahoo_throttle.COOLDOWN_SECONDS, abs=1.0
    )


def test_research_leaves_missing_fields_none(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Bare:
        fast_info = None
        info = {"shortName": "Bare Co"}

    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _Bare())
    out = research("BARE")

    assert out["financials"]["revenue"] is None
    assert out["financials"]["debt_to_equity"] is None
    assert out["profile"]["sector"] is None
    assert out["valuation"]["price_to_sales"] is None
    assert out["valuation"]["ev_ebitda"] is None
    assert out["name"] == "Bare Co"


# --- caching + Alpaca fallback (the Yahoo rate-limit wall) -------------------


def _yf_rate_limited(sym, timeout=12.0):
    raise RuntimeError("YFRateLimitError: Too Many Requests")


def test_research_uses_ttl_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def ticker(sym, timeout=12.0):
        calls["n"] += 1
        return _StubTicker()

    monkeypatch.setattr(equity_research, "_ticker", ticker)

    first = research("CACHE")
    second = research("CACHE")

    assert calls["n"] == 1, "a tab switch must not refetch within the TTL"
    assert first is second


def test_filings_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    class _T:
        sec_filings = [
            {"date": "2026-11-01", "type": "10-Q", "title": "Q4", "edgarUrl": "https://sec.gov/x"}
        ]

    def ticker(sym, timeout=12.0):
        calls["n"] += 1
        return _T()

    monkeypatch.setattr(equity_research, "_ticker", ticker)

    first = equity_research.filings("CACHEF")
    second = equity_research.filings("CACHEF")

    assert calls["n"] == 1
    assert first == second
    assert first["filings"][0]["form"] == "10-Q"


def test_research_falls_back_to_alpaca_snapshot_when_yfinance_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = {
        "latestTrade": {"t": "2026-12-16T16:01:38Z", "p": 275.25},
        "dailyBar": {"t": "2026-12-16T05:00:00Z", "o": 274.0, "h": 276.5, "l": 273.5, "c": 275.25, "v": 42_000_000},
        "prevDailyBar": {"c": 271.25},
    }
    seen: dict = {}

    def fake_snapshot(sym, headers, feed):
        seen.update(sym=sym, feed=feed)
        return snapshot

    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings())
    monkeypatch.setattr(equity_research, "_snapshot_request", fake_snapshot)

    out = research("msft")

    assert out["symbol"] == "MSFT"
    assert out["source"] == "alpaca-snapshot"
    assert "error" not in out
    assert seen == {"sym": "MSFT", "feed": "sip"}
    q = out["quote"]
    assert q["last"] == 275.25
    assert q["prev_close"] == 271.25
    assert q["change"] == 4.0
    assert q["change_pct"] == 0.0147  # 4.0 / 271.25 to 4dp
    assert q["open"] == 274.0 and q["high"] == 276.5 and q["low"] == 273.5
    assert q["volume"] == 42_000_000
    assert q["timestamp"] == int(
        dt.datetime(2026, 12, 16, 16, 1, 38, tzinfo=dt.timezone.utc).timestamp()
    )
    assert q["market_cap"] is None
    assert out["note"].startswith("Yahoo rate-limited (RuntimeError)")
    # Full shape with honest blanks, so no screen has to special-case it.
    assert out["financials"]["revenue"] is None
    assert out["valuation"]["pe"] is None
    assert out["share_stats"]["shares_out"] is None
    assert out["range"]["today_high"] == 276.5


def test_snapshot_falls_back_to_secondary_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    feeds: list[str] = []

    def fake_snapshot(sym, headers, feed):
        feeds.append(feed)
        if feed == "sip":
            raise RuntimeError("403 subscription does not permit querying recent SIP data")
        return {"latestTrade": {"p": 10.0}, "prevDailyBar": {"c": 9.5}}

    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings())
    monkeypatch.setattr(equity_research, "_snapshot_request", fake_snapshot)

    out = research("FEED")

    assert feeds == ["sip", "iex"]
    assert out["source"] == "alpaca-snapshot"
    assert out["quote"]["last"] == 10.0
    assert out["quote"]["change"] == 0.5


def test_research_reports_yfinance_error_when_snapshot_also_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(sym, headers, feed):
        raise RuntimeError("snapshot 500")

    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings())
    monkeypatch.setattr(equity_research, "_snapshot_request", boom)

    out = research("BOTH")

    assert out["source"] == "yfinance"
    assert out["error"] == "RuntimeError: YFRateLimitError: Too Many Requests"

    # Without keys there is no snapshot attempt at all.
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings(key=""))
    out2 = research("NOKEYS")
    assert out2["source"] == "yfinance"
    assert "YFRateLimitError" in out2["error"]


def test_research_serves_the_last_good_payload_while_rate_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rate-limited fetch answers from the last success, not the snapshot."""
    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _StubTicker())
    first = research("STALE1")

    assert first["source"] == "yfinance"
    assert "stale" not in first

    # The TTL expires and Yahoo starts rate limiting: the fundamentals must
    # still be there, flagged stale, with a note that names the reason.
    equity_research._research_cache.clear()
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)

    out = research("STALE1")

    assert out["source"] == "yfinance"
    assert out["stale"] is True
    assert out["valuation"]["pe"] == 28.12
    assert out["financials"]["revenue"] == 400_000_000_000  # fundamentals intact
    assert out["note"].startswith("Yahoo rate-limited (RuntimeError)")
    assert "cached" in out["note"]

    # A stale answer must not re-enter the TTL cache as fresh.
    equity_research._research_cache.clear()
    out2 = research("STALE1")
    assert out2["stale"] is True


def test_a_rate_limit_puts_yfinance_on_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    """After one 429, no new symbol triggers a yfinance call for the window."""
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings(key=""))

    research("CD1")

    assert yahoo_throttle.in_cooldown()

    called = {"n": 0}

    def counting(sym, timeout=12.0):
        called["n"] += 1
        raise RuntimeError("must not be reached")

    monkeypatch.setattr(equity_research, "_ticker", counting)
    out = research("CD2")

    assert called["n"] == 0, "cooldown must skip yfinance entirely"
    assert "error" in out
    assert "YFRateLimitError" in out["error"]


def test_stale_payloads_round_trip_through_disk(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Last-good payloads survive a process restart via the cache file."""
    monkeypatch.setattr(equity_research, "_save_stale_to_disk", _real_save)
    monkeypatch.setattr(equity_research, "_STALE_FILE", tmp_path / "stale.json")
    monkeypatch.setattr(equity_research, "_last_stale_save", 0.0)
    monkeypatch.setattr(equity_research, "_ticker", lambda sym, timeout=12.0: _StubTicker())

    research("DISK1")

    assert (tmp_path / "stale.json").exists()

    # A "restart": clear memory and reload from the file.
    equity_research._stale.clear()
    equity_research._load_stale_from_disk()

    assert equity_research._stale["DISK1"]["valuation"]["pe"] == 28.12


def test_news_carries_sentiment_polarity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Per-symbol Alpaca rows carry a keyword/model polarity per headline."""
    rows = [
        {
            "created_at": "2026-12-18T10:00:00Z",
            "source": "Benzinga",
            "headline": "Apple beats estimates",
            "summary": "s",
            "url": "https://example.com/a",
        },
        {
            "created_at": None,
            "source": None,
            "headline": "Neutral chatter",
            "summary": None,
            "url": None,
        },
    ]
    monkeypatch.setattr(equity_research, "get_settings", lambda: _alpaca_settings())
    monkeypatch.setattr(equity_research, "_news_request", lambda sym, limit, headers: rows)

    out = equity_research.news("aapl")

    assert out["symbol"] == "AAPL"
    assert out["news"][0]["polarity"] == 1.0
    assert out["news"][1]["polarity"] is None  # silence, not neutral


def _frame(rows: int = 80) -> pd.DataFrame:
    idx = pd.date_range("2026-08-03", periods=rows, freq="B").normalize()
    return pd.DataFrame(
        {
            "open": [100.0 + i for i in range(rows)],
            "high": [101.0 + i for i in range(rows)],
            "low": [99.0 + i for i in range(rows)],
            "close": [100.5 + i for i in range(rows)],
            "volume": [1_000.0 + i for i in range(rows)],
        },
        index=idx,
    )


def test_candles_fall_back_to_alpaca_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _frame(80)
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: frame)

    out = equity_research.candles("AAPL", "1mo")

    assert out["source"] == "alpaca"
    assert "error" not in out
    assert len(out["candles"]) == 31  # 1mo cuts the frame to the last 31 bars
    last = out["candles"][-1]
    assert last["close"] == 179.5  # 100.5 + 79
    assert last["volume"] == 1079
    assert last["time"] == int(frame.index[-1].tz_localize("UTC").timestamp())


def test_candles_error_when_bars_are_also_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: None)

    out = equity_research.candles("AAPL", "1mo")

    assert out["candles"] == []
    assert out["error"] == "RuntimeError: YFRateLimitError: Too Many Requests"


def test_candles_resolve_the_bare_crypto_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    """A path param cannot carry a slash; "dogeusd" must find the pair's bars."""
    frame = _frame(80)
    seen: list[str] = []

    def fake_frame(sym):
        seen.append(sym)
        return frame

    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "frame_for", fake_frame)

    out = equity_research.candles("dogeusd", "1mo")

    assert seen == ["DOGE/USD"], "the bare broker form resolves to the pair"
    assert out["source"] == "alpaca"
    assert out["symbol"] == "DOGE/USD"


def test_sub_dollar_candles_keep_their_decimals(monkeypatch: pytest.MonkeyPatch) -> None:
    """A $0.05 coin charted at 2 dp would be flat; OHLC keeps 6 dp below $1."""
    idx = pd.bdate_range("2026-08-03", periods=80)
    frame = pd.DataFrame(
        {
            "open": [0.050123] * 80,
            "high": [0.052345] * 80,
            "low": [0.048901] * 80,
            "close": [0.050456] * 80,
            "volume": [1000.0] * 80,
        },
        index=idx,
    )
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: frame)

    out = equity_research.candles("dogeusd", "1mo")

    assert out["candles"][-1]["close"] == 0.050456
    assert out["candles"][-1]["low"] == 0.048901


def test_candles_skip_yfinance_while_the_gate_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chart is the last path that would have kept knocking during a cooldown."""
    yahoo_throttle.mark_rate_limited(RuntimeError("YFRateLimitError: Too Many Requests"))
    called = {"n": 0}

    def counting(sym, timeout=12.0):
        called["n"] += 1
        raise AssertionError("the gate must stop the chart before it reaches yfinance")

    monkeypatch.setattr(equity_research, "_ticker", counting)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: _frame(80))

    out = equity_research.candles("AAPL", "1mo")

    assert called["n"] == 0
    assert out["source"] == "alpaca", "the Alpaca bars are the same frame the tab reads"

    # No bars either: the payload names the reason instead of looking empty.
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: None)
    out2 = equity_research.candles("AAPL", "1mo")

    assert out2["candles"] == []
    assert "YFRateLimitError" in out2["error"]


def test_a_chart_429_puts_the_whole_process_on_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A throttled history call must silence the batch too, not just the chart."""
    monkeypatch.setattr(equity_research, "_ticker", _yf_rate_limited)
    monkeypatch.setattr(equity_research, "frame_for", lambda sym: _frame(80))

    out = equity_research.candles("AAPL", "1mo")

    assert out["source"] == "alpaca"
    assert yahoo_throttle.in_cooldown()


def test_filings_skip_yfinance_while_the_gate_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    yahoo_throttle.mark_rate_limited(RuntimeError("YFRateLimitError: Too Many Requests"))
    called = {"n": 0}

    def counting(sym, timeout=12.0):
        called["n"] += 1
        return SimpleNamespace(sec_filings=[])

    monkeypatch.setattr(equity_research, "_ticker", counting)

    out = equity_research.filings("FILED1")

    assert called["n"] == 0
    assert out["filings"] == []
    assert "YFRateLimitError" in out["error"]


def test_intraday_candles_use_the_alpaca_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    idx = pd.to_datetime(["2026-12-23 14:30", "2026-12-23 14:35"])
    frame = pd.DataFrame(
        {
            "open": [0.051, 0.052],
            "high": [0.052, 0.053],
            "low": [0.050, 0.051],
            "close": [0.0515, 0.0525],
            "volume": [100.0, 200.0],
        },
        index=idx,
    )
    seen: dict = {}

    def fake_frame(sym, timeframe, days):
        seen.update(sym=sym, timeframe=timeframe, days=days)
        return frame

    monkeypatch.setattr(equity_research, "intraday_frame", fake_frame)

    out = equity_research.intraday_candles("dogeusd", "5m")

    assert seen == {"sym": "DOGE/USD", "timeframe": "5Min", "days": 5}
    assert out["source"] == "alpaca"
    assert len(out["candles"]) == 2
    first = out["candles"][0]
    assert first["close"] == 0.0515
    assert first["time"] == int(pd.Timestamp("2026-12-23 14:30").tz_localize("UTC").timestamp())


def test_intraday_candles_reject_unknown_interval() -> None:
    out = equity_research.intraday_candles("AMD", "2m")
    assert out["candles"] == []
    assert "unknown interval" in out["error"]