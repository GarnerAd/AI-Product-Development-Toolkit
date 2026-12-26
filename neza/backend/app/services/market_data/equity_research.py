"""Equity research payload (Phase 13): quote + fundamentals + analyst view.

Fetched live from yfinance with a hard wall-clock timeout. Every field is
best-effort: a missing or unavailable field is `None`, and the caller renders
`—` rather than inventing a number.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

import httpx
import pandas as pd
import yfinance as yf

from ...config import get_settings
from ..indicators import technical as ind
from ..universe import CRYPTO_UNIVERSE, SECTOR_ETFS, UNIVERSE
from . import yahoo_throttle
from .bars import daily_closes, frame_for, intraday_frame
from .cache import TTLCache
from .news_sentiment import score_headlines

# Sessions of returns compared in `relationships`, and the cap on `filings`.
REL_WINDOW = 60
FILINGS_LIMIT = 20

# Alpaca's news feed (served from the data host, same keys as the bars API) and
# the cap on `news`. The endpoint allows 50 a page; 20 fills a tab.
NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
NEWS_LIMIT = 20
# One page of 50 covers the analyst's whole shortlist in a single request.
NEWS_BATCH_LIMIT = 50

# Snapshot endpoint: last trade + today's/previous bar, same keys as the bars.
STOCKS_SNAPSHOT_URL = "https://data.alpaca.markets/v2/stocks/snapshots"

# yfinance's `info` is the call that throttles ("*** YAHOO! FINANCE IS
# CURRENTLY DOWN! ***"), so a payload — including a failure — is held briefly:
# a tab switch must not refetch, and a throttled call must not be retried on
# every click. Filings share the window because they come from the same ticker.
RESEARCH_TTL = 120.0
_research_cache = TTLCache[dict](default_ttl=RESEARCH_TTL)
_filings_cache = TTLCache[dict](default_ttl=RESEARCH_TTL)

# Yahoo's rate limiter punishes bursts of `info` calls for the whole IP, so the
# fetches are paced, one 429 puts every yfinance call on cooldown (the gate is
# `yahoo_throttle`, shared with the market-data batches), and the last good
# payload per symbol is kept so a rate-limited fetch answers from it (flagged
# `stale`) instead of degrading to the quote-only snapshot.
_YF_MIN_INTERVAL = 2.0
_yf_lock = threading.Lock()
_last_yf_call = 0.0
# Symbol -> last successful full payload; never the snapshot fallback.
_stale: dict[str, dict] = {}
# Persisted so a restart during a Yahoo rate-limit window still serves the
# fundamentals fetched earlier. backend/.cache is gitignored for this file.
_STALE_FILE = Path(__file__).resolve().parents[3] / ".cache" / "research_stale.json"
_last_stale_save = 0.0
_STALE_SAVE_INTERVAL = 30.0


def _load_stale_from_disk() -> None:
    """Restore last-good payloads saved by a previous process."""
    try:
        raw = json.loads(_STALE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a missing or corrupt cache is not an error
        return
    if not isinstance(raw, dict):
        return
    with _yf_lock:
        for sym, payload in raw.items():
            if isinstance(sym, str) and isinstance(payload, dict):
                _stale[sym] = payload


def _save_stale_to_disk() -> None:
    """Persist the last-good payloads; best-effort, throttled."""
    global _last_stale_save
    now = time.monotonic()
    if now - _last_stale_save < _STALE_SAVE_INTERVAL:
        return
    _last_stale_save = now
    try:
        _STALE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STALE_FILE.write_text(json.dumps(_stale), encoding="utf-8")
    except Exception:  # noqa: BLE001 — persistence must never block research
        pass


_load_stale_from_disk()


def _ticker(symbol: str, timeout: float = 12.0):
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(lambda: yf.Ticker(symbol))
    try:
        ticker = future.result(timeout=timeout)
    except FutureTimeout as exc:
        raise RuntimeError("yfinance timed out") from exc
    finally:
        executor.shutdown(wait=False)
    return ticker


def _f(value, dp: int = 2):
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    # NaN shows up whenever a ratio is undefined (e.g. RSI on a flat series);
    # it is not JSON-serialisable, so it becomes a missing value instead.
    if out != out:
        return None
    return round(out, dp)


def _price_dp(value) -> int:
    """Rounding for an OHLC value: crypto trades at 0.05 and needs the digits."""
    try:
        v = abs(float(value))
    except (TypeError, ValueError):
        return 2
    return 6 if v < 1 else 4 if v < 10 else 2


# Broker crypto symbols lose their slash in a path param ("DOGEUSD"); the bars
# API and frames use the pair form, so the bare form is resolved back here.
_CRYPTO_BARE = {pair.replace("/", ""): pair for pair, _sector in CRYPTO_UNIVERSE}


def _resolve_symbol(symbol: str) -> str:
    up = (symbol or "").strip().upper()
    return up if "/" in up else _CRYPTO_BARE.get(up, up)


def candles(symbol: str, period: str = "1y") -> dict:
    """OHLCV history for a ticker, shaped for lightweight-charts.

    yfinance first; when Yahoo throttles the history call (or returns nothing)
    the cached Alpaca daily bars stand in, so the chart does not die on a
    rate-limited day. Those are the same frames the Technicals tab and the
    backtester read, which keeps what you see on the chart and in the numbers
    agreeing with each other. While the shared cool-down is open the bars go
    in first: the request would only earn another 429.
    """
    sym = _resolve_symbol(symbol)
    if yahoo_throttle.in_cooldown():
        # Yahoo already has the IP: the Alpaca daily bars are the same frame the
        # Technicals tab and the backtester read, so the chart can be drawn
        # without sending the request that would only earn another 429.
        bars = _bars_candles(sym, period)
        if bars:
            return {"symbol": sym, "candles": bars, "source": "alpaca"}
        reason = _cooldown_reason()
        return {"symbol": sym, "candles": [], "error": f"{type(reason).__name__}: {reason}"}
    try:
        t = _ticker(sym)
        df = t.history(period=period, interval="1d", auto_adjust=True, timeout=15)
    except Exception as exc:  # noqa: BLE001
        # `Ticker.history` re-raises a 429 even with raise_errors off, so the
        # chart is one of the paths that can put the whole process on cooldown.
        if _is_rate_limit(exc):
            _mark_rate_limited(exc)
        bars = _bars_candles(sym, period)
        if bars:
            return {"symbol": sym, "candles": bars, "source": "alpaca"}
        return {"symbol": sym, "candles": [], "error": f"{type(exc).__name__}: {exc}"}

    if df is None or df.empty:
        bars = _bars_candles(sym, period)
        if bars:
            return {"symbol": sym, "candles": bars, "source": "alpaca"}
        return {"symbol": sym, "candles": [], "error": "no history"}
    # Yahoo answered, so the rate-limit gate stops escalating its cool-down.
    yahoo_throttle.record_success()
    out = []
    for ts, row in df.iterrows():
        vol = row.get("Volume")
        out.append(
            {
                "time": int(ts.timestamp()),
                "open": _f(row.get("Open"), _price_dp(row.get("Open"))),
                "high": _f(row.get("High"), _price_dp(row.get("High"))),
                "low": _f(row.get("Low"), _price_dp(row.get("Low"))),
                "close": _f(row.get("Close"), _price_dp(row.get("Close"))),
                "volume": int(vol) if vol is not None and vol == vol else 0,
            }
        )
    return {"symbol": sym, "candles": out}


# Calendar days per chart period, for cutting the cached frame to the window.
CANDLE_PERIOD_DAYS = {"1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "5y": 1826}


def _bars_candles(sym: str, period: str) -> list[dict]:
    """Alpaca daily bars shaped like the yfinance candles, or [] when absent."""
    try:
        frame = frame_for(sym)
    except Exception:  # noqa: BLE001
        return []
    if frame is None or frame.empty:
        return []
    days = CANDLE_PERIOD_DAYS.get(period, 366)
    tail = frame.tail(days)
    out = []
    for ts, row in tail.iterrows():
        stamp = ts.tz_localize("UTC") if ts.tzinfo is None else ts
        vol = row.get("volume")
        out.append(
            {
                "time": int(stamp.timestamp()),
                "open": _f(row.get("open"), _price_dp(row.get("open"))),
                "high": _f(row.get("high"), _price_dp(row.get("high"))),
                "low": _f(row.get("low"), _price_dp(row.get("low"))),
                "close": _f(row.get("close"), _price_dp(row.get("close"))),
                "volume": int(vol) if vol is not None and vol == vol else 0,
            }
        )
    return out


# Intraday intervals the position chart can request: Alpaca timeframe plus the
# calendar days of history that fill a chart without hitting the bar cap.
INTRADAY_INTERVALS = {"5m": ("5Min", 5), "15m": ("15Min", 10), "1h": ("1Hour", 60)}


def intraday_candles(symbol: str, interval: str = "5m") -> dict:
    """Intraday OHLCV for a ticker, shaped like `candles()`.

    Alpaca bars only: yfinance's intraday history sits behind the same rate
    limit as its `info`, and the bars endpoint already answers the daily
    chart. Timestamps are the bar's UTC epoch seconds, so the chart draws the
    real intraday clock.
    """
    sym = _resolve_symbol(symbol)
    spec = INTRADAY_INTERVALS.get(interval)
    if spec is None:
        return {"symbol": sym, "candles": [], "error": f"unknown interval {interval}"}
    timeframe, days = spec
    frame = intraday_frame(sym, timeframe, days)
    if frame is None or frame.empty:
        return {"symbol": sym, "candles": [], "error": "no intraday bars"}
    out = []
    for ts, row in frame.iterrows():
        out.append(
            {
                "time": int(ts.tz_localize("UTC").timestamp()),
                "open": _f(row.get("open"), _price_dp(row.get("open"))),
                "high": _f(row.get("high"), _price_dp(row.get("high"))),
                "low": _f(row.get("low"), _price_dp(row.get("low"))),
                "close": _f(row.get("close"), _price_dp(row.get("close"))),
                "volume": int(row.get("volume") or 0),
            }
        )
    return {"symbol": sym, "candles": out, "source": "alpaca", "interval": interval}


def _yf_pace() -> None:
    """Space yfinance network calls; `info` is the call Yahoo throttles."""
    global _last_yf_call
    with _yf_lock:
        wait = _YF_MIN_INTERVAL - (time.monotonic() - _last_yf_call)
        if wait > 0:
            time.sleep(wait)
        _last_yf_call = time.monotonic()


def _is_rate_limit(exc: Exception) -> bool:
    """Yahoo throttling surfaces as YFRateLimitError or inside the message."""
    return yahoo_throttle.is_rate_limit(exc)


def _mark_rate_limited(exc: Exception) -> None:
    """Put every yfinance call on cooldown; Yahoo blocks the whole IP.

    The gate is shared with the market-data batches (`yahoo_throttle`), so a
    rate-limited fundamentals call also stops the overview from re-firing.
    """
    yahoo_throttle.mark_rate_limited(exc)


def _cooldown_reason() -> Exception:
    """The error to name while the shared gate is open.

    `last_error` is the original failure — a `YFRateLimitError` from whichever
    path earned it — so a payload served under the cool-down still says why.
    """
    return yahoo_throttle.last_error() or RuntimeError(
        "yfinance on cooldown after a Yahoo rate limit"
    )


def _stale_payload(sym: str, reason: Exception) -> dict | None:
    """The last good payload for `sym`, flagged stale, or None if never fetched."""
    base = _stale.get(sym)
    if base is None:
        return None
    payload = dict(base)
    payload["stale"] = True
    payload["note"] = (
        f"Yahoo rate-limited ({type(reason).__name__}) — showing the cached "
        f"snapshot from {base.get('as_of', 'earlier')}."
    )
    return payload


def research(symbol: str) -> dict:
    """Cached wrapper: the payload costs a yfinance `info` call per symbol.

    Only successful payloads are cached — a rate-limited fetch must not pin
    the degraded snapshot for the TTL. On failure the last good payload is
    served (flagged `stale`), else the Alpaca snapshot fallback, and the
    rate limit puts all yfinance calls on cooldown so Yahoo's limiter is not
    hammered by tab-switches.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return _research(sym)
    cached = _research_cache.get(sym)
    if cached is not None:
        return cached
    payload = _research(sym)
    if payload.get("source") == "yfinance" and "error" not in payload and not payload.get("stale"):
        _research_cache.set(sym, payload)
        with _yf_lock:
            _stale[sym] = payload
        _save_stale_to_disk()
    return payload


def _research(symbol: str) -> dict:
    """Live quote + fundamentals + analyst view for one ticker."""
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"symbol": sym, "error": "no symbol"}

    if yahoo_throttle.in_cooldown():
        reason = _cooldown_reason()
        stale = _stale_payload(sym, reason)
        if stale is not None:
            return stale
        fallback = _snapshot_payload(sym, reason)
        if fallback is not None:
            return fallback
        return {"symbol": sym, "source": "yfinance", "error": f"{type(reason).__name__}: {reason}"}

    try:
        _yf_pace()
        t = _ticker(sym)
        info = t.info or {}
        fi = getattr(t, "fast_info", None)
    except Exception as exc:  # noqa: BLE001 — report the reason, never raise
        if _is_rate_limit(exc):
            _mark_rate_limited(exc)
        stale = _stale_payload(sym, exc)
        if stale is not None:
            return stale
        fallback = _snapshot_payload(sym, exc)
        if fallback is not None:
            return fallback
        return {"symbol": sym, "source": "yfinance", "error": f"{type(exc).__name__}: {exc}"}

    # `info` came back: Yahoo is answering this IP again, so the gate's
    # escalating cool-down starts from the base window next time.
    yahoo_throttle.record_success()

    def g(key, default=None):
        v = info.get(key)
        return v if v is not None else default

    fast = {}
    if fi is not None:
        for key in ("last_price", "previous_close", "open", "day_high", "day_low", "last_volume", "market_cap", "year_high", "year_low", "currency"):
            try:
                fast[key] = getattr(fi, key, None)
            except Exception:  # noqa: BLE001
                fast[key] = None

    last = fast.get("last_price")
    prev = fast.get("previous_close")
    change = (last - prev) if last is not None and prev else None
    change_pct = (change / prev) if change is not None and prev else None

    return {
        "symbol": sym,
        "name": g("longName") or g("shortName") or sym,
        "exchange": g("fullExchangeName") or g("exchange"),
        "currency": fast.get("currency") or g("currency", "USD"),
        "market_state": g("marketState"),
        "as_of": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "yfinance",
        "quote": {
            "last": _f(last),
            "change": _f(change),
            "change_pct": _f(change_pct, 4),
            "open": _f(fast.get("open")),
            "high": _f(fast.get("day_high")),
            "low": _f(fast.get("day_low")),
            "prev_close": _f(prev),
            "volume": fast.get("last_volume"),
            "market_cap": fast.get("market_cap"),
            "timestamp": g("regularMarketTime"),
        },
        "valuation": {
            "pe": _f(g("trailingPE")),
            "fwd_pe": _f(g("forwardPE")),
            "peg": _f(g("pegRatio")),
            "pb": _f(g("priceToBook")),
            "price_to_sales": _f(g("priceToSalesTrailing12Months")),
            "ev_ebitda": _f(g("enterpriseToEbitda")),
            "div_yield": _f(g("dividendYield"), 4),  # fraction, 0.03 = 3%
            "beta": _f(g("beta")),
        },
        "profile": {
            "sector": g("sector"),
            "industry": g("industry"),
            "employees": g("fullTimeEmployees"),
            "country": g("country"),
            "website": g("website"),
        },
        # Summary figures only (latest reported). Multi-year statements would be
        # three more HTTP requests per ticker, so they are not wired here.
        "financials": {
            "revenue": g("totalRevenue"),
            "gross_margins": _f(g("grossMargins"), 4),
            "operating_margins": _f(g("operatingMargins"), 4),
            "ebitda": g("ebitda"),
            "free_cashflow": g("freeCashflow"),
            "total_debt": g("totalDebt"),
            "total_cash": g("totalCash"),
            # yfinance reports this as a percentage (154.0 = 1.54x).
            "debt_to_equity": _f(g("debtToEquity")),
            "current_ratio": _f(g("currentRatio")),
            "trailing_eps": _f(g("trailingEps")),
            "forward_eps": _f(g("forwardEps")),
            "book_value": _f(g("bookValue")),
            "revenue_per_share": _f(g("revenuePerShare")),
        },
        "analyst": {
            "high": _f(g("targetHighPrice")),
            "mean": _f(g("targetMeanPrice")),
            "low": _f(g("targetLowPrice")),
            "count": g("numberOfAnalystOpinions"),
            "consensus": g("recommendationKey"),
        },
        "share_stats": {
            "shares_out": g("sharesOutstanding"),
            "float": g("floatShares"),
            "insider_pct": _f(g("heldPercentInsiders"), 4),
            "inst_pct": _f(g("heldPercentInstitutions"), 4),
            "short_pct": _f(g("shortPercentOfFloat"), 4),
        },
        "profitability": {
            "margins": _f(g("profitMargins"), 4),
            "roa": _f(g("returnOnAssets"), 4),
            "roe": _f(g("returnOnEquity"), 4),
        },
        "growth": {
            "earnings": _f(g("earningsGrowth"), 4),
            "revenue": _f(g("revenueGrowth"), 4),
        },
        "range": {
            "high_52w": _f(g("fiftyTwoWeekHigh") or fast.get("year_high")),
            "low_52w": _f(g("fiftyTwoWeekLow") or fast.get("year_low")),
            "today_high": _f(fast.get("day_high")),
            "today_low": _f(fast.get("day_low")),
        },
    }


def _snapshot_request(symbol: str, headers: dict[str, str], feed: str) -> dict:
    resp = httpx.get(
        STOCKS_SNAPSHOT_URL,
        params={"symbols": symbol, "feed": feed},
        headers=headers,
        timeout=10.0,
    )
    resp.raise_for_status()
    return resp.json().get(symbol) or {}


def _stamp(value) -> int | None:
    """Alpaca stamps are ISO UTC strings; the payload carries unix seconds."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return int(dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _snapshot_payload(sym: str, reason: Exception) -> dict | None:
    """Full research payload with only the quote filled, from Alpaca's snapshot.

    yfinance's `info` is the call Yahoo throttles; the snapshot endpoint runs on
    the broker keys neza already holds and can still answer "what is it trading
    at". The shape is identical to a full payload so no screen has to special-
    case it — every fundamental field is `None` and `note` says why. Returns
    `None` when the snapshot cannot answer either, so the caller reports the
    original yfinance error instead of a fake success.
    """
    headers = _alpaca_news_headers()
    if not all(headers.values()):
        return None
    settings = get_settings()
    feed = getattr(settings, "alpaca_bars_feed", "sip") or "sip"
    alt = getattr(settings, "alpaca_market_data_feed", "") or ""
    try:
        snap = _snapshot_request(sym, headers, feed)
    except Exception:  # noqa: BLE001 — a venue-restricted feed is not a failure yet
        if not alt or alt == feed:
            return None
        try:
            snap = _snapshot_request(sym, headers, alt)
        except Exception:  # noqa: BLE001
            return None
    if not snap:
        return None

    trade = snap.get("latestTrade") or {}
    daily = snap.get("dailyBar") or {}
    prev_bar = snap.get("prevDailyBar") or {}
    last = _f(trade.get("p") if trade.get("p") is not None else daily.get("c"))
    prev = _f(prev_bar.get("c"))
    change = (last - prev) if last is not None and prev else None
    volume = daily.get("v")
    volume = int(volume) if isinstance(volume, (int, float)) else None

    return {
        "symbol": sym,
        "name": sym,
        "exchange": None,
        "currency": "USD",
        "market_state": None,
        "as_of": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "alpaca-snapshot",
        "note": (
            f"{'Yahoo rate-limited' if _is_rate_limit(reason) else 'yfinance unavailable'} "
            f"({type(reason).__name__}) — the quote is Alpaca's latest snapshot; "
            "fundamentals, analyst and share fields are missing."
        ),
        "quote": {
            "last": last,
            "change": _f(change),
            "change_pct": _f(change / prev, 4) if change is not None and prev else None,
            "open": _f(daily.get("o")),
            "high": _f(daily.get("h")),
            "low": _f(daily.get("l")),
            "prev_close": prev,
            "volume": volume,
            "market_cap": None,
            "timestamp": _stamp(trade.get("t") or daily.get("t")),
        },
        "valuation": {
            "pe": None, "fwd_pe": None, "peg": None, "pb": None,
            "price_to_sales": None, "ev_ebitda": None, "div_yield": None, "beta": None,
        },
        "profile": {"sector": None, "industry": None, "employees": None, "country": None, "website": None},
        "financials": {
            "revenue": None, "gross_margins": None, "operating_margins": None, "ebitda": None,
            "free_cashflow": None, "total_debt": None, "total_cash": None,
            "debt_to_equity": None, "current_ratio": None, "trailing_eps": None,
            "forward_eps": None, "book_value": None, "revenue_per_share": None,
        },
        "analyst": {"high": None, "mean": None, "low": None, "count": None, "consensus": None},
        "share_stats": {"shares_out": None, "float": None, "insider_pct": None, "inst_pct": None, "short_pct": None},
        "profitability": {"margins": None, "roa": None, "roe": None},
        "growth": {"earnings": None, "revenue": None},
        "range": {"high_52w": None, "low_52w": None, "today_high": _f(daily.get("h")), "today_low": _f(daily.get("l"))},
    }


def technicals(symbol: str) -> dict:
    """Indicators computed from real daily bars (not yfinance).

    Bars come from the same cached Alpaca frames the backtester uses, so the
    numbers here agree with what a backtest of this symbol would have seen.
    Without bars the answer is an explicit error, never a synthetic series.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"symbol": sym, "error": "no symbol"}
    try:
        frame = frame_for(sym)
    except Exception as exc:  # noqa: BLE001 — report the reason, never raise
        return {"symbol": sym, "error": f"{type(exc).__name__}: {exc}"}
    if frame is None or frame.empty:
        return {"symbol": sym, "error": "no bars"}

    close = frame["close"]
    last = float(close.iloc[-1])

    def sma(n: int):
        return _f(close.rolling(n).mean().iloc[-1]) if len(close) >= n else None

    def mom(n: int):
        return _f(ind.momentum(close, n).iloc[-1], 4) if len(close) > n else None

    rsi_14 = _f(ind.rsi(close, 14).iloc[-1]) if len(close) > 14 else None
    atr_14 = _f(ind.atr(frame["high"], frame["low"], close, 14).iloc[-1]) if len(close) > 14 else None
    high_52w = _f(float(frame["high"].tail(253).max()))
    low_52w = _f(float(frame["low"].tail(253).min()))
    returns = close.pct_change().dropna()

    return {
        "symbol": sym,
        "as_of": str(frame.index[-1].date()),
        "close": _f(last),
        "bars": int(len(frame)),
        "sma": {"s20": sma(20), "s50": sma(50), "s200": sma(200)},
        "rsi_14": rsi_14,
        "atr_14": atr_14,
        "atr_pct": _f(atr_14 / last, 4) if atr_14 is not None and last else None,
        "vol_60d": _f(ind.realized_vol(returns.tail(REL_WINDOW).to_numpy()), 4),
        "momentum": {"m1": mom(21), "m3": mom(63), "m6": mom(126), "m12": mom(252)},
        "high_52w": high_52w,
        "low_52w": low_52w,
        "pct_from_high": _f(last / high_52w - 1.0, 4) if high_52w else None,
        "pct_from_low": _f(last / low_52w - 1.0, 4) if low_52w else None,
        "max_drawdown_1y": _f(ind.max_drawdown(close.tail(253)), 4),
    }


def relationships(symbol: str) -> dict:
    """60-session return correlation against the app universe and sector ETFs.

    This is price co-movement, not a supply-chain or ownership graph: there is
    no free, reliable source for those, and inventing edges would be worse than
    showing the correlation that the bars actually support.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"symbol": sym, "window": REL_WINDOW, "peers": [], "error": "no symbol"}

    etf_symbols = list(dict.fromkeys(SECTOR_ETFS.values()))
    peers = [s for s, _ in UNIVERSE if s != sym]
    symbols = list(dict.fromkeys([sym, *peers, *etf_symbols]))
    try:
        closes = daily_closes(symbols)
    except Exception as exc:  # noqa: BLE001
        return {"symbol": sym, "window": REL_WINDOW, "peers": [], "error": f"{type(exc).__name__}: {exc}"}

    own = closes.get(sym)
    if own is None or len(own) < REL_WINDOW + 1:
        return {"symbol": sym, "window": REL_WINDOW, "peers": [], "error": "no bars"}

    rets = pd.DataFrame({s: closes[s].pct_change() for s in symbols if s in closes}).tail(REL_WINDOW)
    sector_of = dict(UNIVERSE)
    etf_sector = {tk: name for name, tk in SECTOR_ETFS.items()}
    out: list[dict] = []
    for other in [*peers, *etf_symbols]:
        if other == sym or other not in rets:
            continue
        pair = pd.concat([rets[sym], rets[other]], axis=1).dropna()
        if len(pair) < 20:
            continue
        corr = float(pair.iloc[:, 0].corr(pair.iloc[:, 1]))
        if corr != corr:  # NaN: a flat series has no correlation
            continue
        is_etf = other in etf_sector
        out.append(
            {
                "symbol": other,
                "sector": etf_sector.get(other) if is_etf else sector_of.get(other),
                "kind": "sector_etf" if is_etf else "peer",
                "corr": _f(corr, 4),
            }
        )
    out.sort(key=lambda r: abs(r["corr"]), reverse=True)
    return {"symbol": sym, "window": REL_WINDOW, "peers": out}


def filings(symbol: str) -> dict:
    """Cached wrapper: SEC filings come off the same throttled ticker object."""
    sym = (symbol or "").strip().upper()
    if not sym:
        return _filings(sym)
    return _filings_cache.get_or_set(sym, lambda: _filings(sym))


def _filings(symbol: str) -> dict:
    """Recent SEC filings via yfinance's secFilings module (US listings only)."""
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"symbol": sym, "filings": [], "error": "no symbol"}
    if yahoo_throttle.in_cooldown():
        # Filings ride the same throttled ticker as `info`; a tab switch during
        # the window must not send the request the gate exists to prevent.
        reason = _cooldown_reason()
        return {"symbol": sym, "filings": [], "error": f"{type(reason).__name__}: {reason}"}
    try:
        t = _ticker(sym)
        raw = t.sec_filings or []
    except Exception as exc:  # noqa: BLE001
        if _is_rate_limit(exc):
            _mark_rate_limited(exc)
        return {"symbol": sym, "filings": [], "error": f"{type(exc).__name__}: {exc}"}

    yahoo_throttle.record_success()
    out = []
    for item in raw[:FILINGS_LIMIT]:
        if not isinstance(item, dict):
            continue
        date = item.get("date")
        out.append(
            {
                "date": date.isoformat() if hasattr(date, "isoformat") else (str(date) if date else None),
                "form": item.get("type"),
                "title": item.get("title"),
                "url": item.get("edgarUrl") or item.get("url"),
            }
        )
    return {"symbol": sym, "filings": out}


def _alpaca_news_headers() -> dict[str, str]:
    """Broker keys double as market-data keys on Alpaca's data host."""
    settings = get_settings()
    return {
        "APCA-API-KEY-ID": settings.alpaca_api_key.strip(),
        "APCA-API-SECRET-KEY": settings.alpaca_secret_key.strip(),
    }


def _news_request(symbol: str, limit: int, headers: dict[str, str]) -> list[dict]:
    resp = httpx.get(
        NEWS_URL,
        params={"symbols": symbol, "limit": limit},
        headers=headers,
        timeout=10.0,
    )
    resp.raise_for_status()
    return resp.json().get("news", [])


def news(symbol: str, limit: int = NEWS_LIMIT) -> dict:
    """Recent per-symbol headlines from Alpaca's news feed.

    yfinance's `Ticker.news` was the obvious free source, but it sits behind
    the same Yahoo wall as the rest of the research payload (on a throttled
    day it raises "*** YAHOO! FINANCE IS CURRENTLY DOWN! ***"), and a news tab
    that dies whenever the fundamentals call is rate-limited is worse than
    none. Alpaca's `/v1beta1/news` takes the key pair neza already holds for
    bars and the broker, filters by symbol server-side, and returns headline,
    source, summary, url and a `created_at` stamp — no new dependency, since
    the call is one `httpx.get` like the bars client.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"symbol": sym, "news": [], "error": "no symbol"}
    headers = _alpaca_news_headers()
    if not all(headers.values()):
        return {"symbol": sym, "news": [], "error": "Alpaca keys not configured"}
    try:
        rows = _news_request(sym, min(max(limit, 1), 50), headers)
    except Exception as exc:  # noqa: BLE001 — report the reason, never raise
        return {"symbol": sym, "news": [], "error": f"{type(exc).__name__}: {exc}"}

    trimmed = [item for item in rows[:limit] if isinstance(item, dict)]
    polarities = score_headlines([(item.get("headline") or "").strip() for item in trimmed])
    out = []
    for item, pol in zip(trimmed, polarities):
        stamp = item.get("created_at")
        out.append(
            {
                "date": str(stamp) if stamp else None,
                "source": item.get("source"),
                "headline": item.get("headline"),
                "summary": item.get("summary"),
                "url": item.get("url"),
                "polarity": pol,
            }
        )
    return {"symbol": sym, "news": out}


def news_batch(symbols: list[str], limit: int = NEWS_BATCH_LIMIT) -> dict[str, list[str]]:
    """Headline strings per symbol from one Alpaca request for the whole list.

    The analyst scores every name in the tradable universe each loop; sixteen
    single-symbol requests would be sixteen chances to be throttled, while
    Alpaca accepts a comma-separated `symbols` list and tags each story with
    the tickers it mentions. Silence is returned as `{}` — no keys, an empty
    list or a failed request all mean "no per-symbol evidence", and the caller
    keeps the broad RSS batch it already has rather than stopping.
    """
    syms = [s.strip().upper() for s in symbols if s and s.strip()]
    if not syms:
        return {}
    headers = _alpaca_news_headers()
    if not all(headers.values()):
        return {}
    try:
        rows = _news_request(",".join(syms), min(max(limit, 1), 50), headers)
    except Exception:  # noqa: BLE001 — degrade to the RSS batch, never raise
        return {}

    wanted = set(syms)
    out: dict[str, list[str]] = {}
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        headline = (item.get("headline") or "").strip()
        if not headline:
            continue
        for tag in item.get("symbols") or []:
            tk = str(tag).strip().upper()
            if tk not in wanted:
                continue
            hits = out.setdefault(tk, [])
            if headline not in hits:
                hits.append(headline)
    return out