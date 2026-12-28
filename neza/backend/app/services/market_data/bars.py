"""Real daily bars from Alpaca, for the agent universe.

`universe.close_series` is a seeded random walk: reproducible and useful for
tests, but not a signal you can trade. Both equity and crypto history come from
the same credentials, so the loop can read actual prices without another
provider (yfinance is rate-limited often enough to be a liability here).

Crypto is included because it is the only instrument class that trades at the
weekend, and the loop should have something real to do then.
"""
from __future__ import annotations

import datetime as dt
import logging

import httpx
import pandas as pd

from ...config import get_settings
from ...schemas.agent import is_option_symbol
from .cache import TTLCache

logger = logging.getLogger(__name__)

STOCKS_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
CRYPTO_BARS_URL = "https://data.alpaca.markets/v1beta3/crypto/us/bars"
# Option contracts are not equities: an OCC symbol in a `/v2/stocks/bars` request
# is a 400 for the whole call, which used to discard every other holding's
# history with it. They have their own endpoint (and a much shorter history).
OPTIONS_BARS_URL = "https://data.alpaca.markets/v1beta1/options/bars"

# Statuses that mean "this request was malformed" — in practice one symbol the
# venue cannot parse — rather than "the provider is down or the key is wrong".
# Only these are worth narrowing to the offending symbol.
SYMBOL_ERROR_STATUS = frozenset({400, 422})
# After this many consecutive per-symbol rejections it is not one bad symbol
# but the request itself (a dead feed, a revoked entitlement), so stop.
MAX_ISOLATION_FAILURES = 6

BARS_TTL = 1800.0      # half an hour is plenty for daily bars
# ~3.4 trading years of calendar days: a 126-day cross-sectional lookback plus
# a 60-day hedge ratio plus walk-forward folds need more than the old ~500 bars.
LOOKBACK_DAYS = 1260
# A bars response is capped (10k bars) and hands back a `next_page_token`; the
# guard stops a misbehaving cursor from looping forever.
PAGE_LIMIT = 10_000
MAX_BAR_PAGES = 25


def _headers() -> dict:
    settings = get_settings()
    return {
        "APCA-API-KEY-ID": settings.alpaca_api_key.strip(),
        "APCA-API-SECRET-KEY": settings.alpaca_secret_key.strip(),
    }


def _to_frame(rows: dict) -> dict[str, pd.DataFrame]:
    """Full OHLCV frames — the backtester and vol surface want more than close.

    Indexes are normalised to the calendar date: equity bars are stamped 00:00
    UTC while crypto bars are stamped 05:00 UTC, and leaving the clock time on
    would make the two series impossible to align (every join would be empty).
    """
    out: dict[str, pd.DataFrame] = {}
    for symbol, bars in rows.items():
        if not bars:
            continue
        index = (
            pd.to_datetime([bar["t"] for bar in bars], utc=True)
            .tz_convert(None)
            .normalize()
        )
        frame = pd.DataFrame(
            {
                "open": [float(bar["o"]) for bar in bars],
                "high": [float(bar["h"]) for bar in bars],
                "low": [float(bar["l"]) for bar in bars],
                "close": [float(bar["c"]) for bar in bars],
                "volume": [float(bar.get("v") or 0.0) for bar in bars],
            },
            index=index,
        )
        # A symbol's history can straddle two pages, and the page cursor
        # repeats the bar it stopped on: one date, one row.
        out[symbol] = frame[~frame.index.duplicated(keep="last")].sort_index()
    return out


def _pages(client: httpx.Client, url: str, params: dict) -> dict[str, list]:
    """Every page of a bars response, merged per symbol.

    The endpoint returns at most 10k bars per call and a `next_page_token` for
    the rest. Asking for the whole universe in one call and ignoring the token
    silently dropped the symbols that did not fit on page one (a 40-name request
    came back with 12), so the gate scored a universe that was only a third of
    what it thought it had.
    """
    rows: dict[str, list] = {}
    token: str | None = None
    for _ in range(MAX_BAR_PAGES):
        page_params = {**params, "page_token": token} if token else params
        resp = client.get(url, params=page_params)
        resp.raise_for_status()
        payload = resp.json()
        for symbol, bars in (payload.get("bars") or {}).items():
            rows.setdefault(symbol, []).extend(bars or [])
        token = payload.get("next_page_token")
        if not token:
            return rows
    logger.warning("bars for %s truncated after %d pages", params.get("symbols"), MAX_BAR_PAGES)
    return rows


def _isolate(
    client: httpx.Client, url: str, symbols: list[str], params: dict
) -> dict[str, list]:
    """Re-request each symbol on its own after a batch was rejected.

    One symbol the endpoint cannot parse rejects the whole call, and the merged
    answer used to be thrown away with it: a single option contract in a list of
    equities left every holding without a price history. Narrowing a 400 to the
    symbol that caused it keeps the rest of the batch.
    """
    rows: dict[str, list] = {}
    rejected: list[str] = []
    for symbol in symbols:
        try:
            rows.update(_pages(client, url, {**params, "symbols": symbol}))
        except httpx.HTTPStatusError:
            rejected.append(symbol)
            if len(rejected) >= MAX_ISOLATION_FAILURES:
                # Not one bad ticker: the request itself is wrong. Let the caller
                # see the failure (it falls back to the other feed, or to nothing).
                raise
    if rejected:
        logger.warning(
            "bars rejected for %s — kept %d of %d symbols",
            ", ".join(rejected),
            len(rows),
            len(symbols),
        )
    return rows


def _batch(
    client: httpx.Client, url: str, symbols: list[str], params: dict, feed: str = ""
) -> dict[str, list]:
    """One batched bars request, narrowed per symbol if the venue rejects it."""
    base = {**params, "symbols": ",".join(symbols)}
    if feed:
        base["feed"] = feed
    try:
        return _pages(client, url, base)
    except httpx.HTTPStatusError as exc:
        if len(symbols) == 1 or exc.response.status_code not in SYMBOL_ERROR_STATUS:
            raise
        logger.warning(
            "bars batch of %d symbols rejected (HTTP %s); retrying one at a time",
            len(symbols),
            exc.response.status_code,
        )
        return _isolate(client, url, symbols, {**params, **({"feed": feed} if feed else {})})


def _fetch(symbols: list[str], days: int) -> dict[str, pd.DataFrame]:
    settings = get_settings()
    if not settings.alpaca_api_key.strip():
        return {}

    start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    # Options first: an OCC symbol has no "/" and is not an equity, so it has to
    # be taken out of the equity list before that request is built.
    options = [s for s in symbols if is_option_symbol(s)]
    equities = [s for s in symbols if "/" not in s and not is_option_symbol(s)]
    crypto = [s for s in symbols if "/" in s]
    out: dict[str, pd.DataFrame] = {}

    with httpx.Client(timeout=25.0, headers=_headers()) as client:
        if equities:
            params = {"timeframe": "1Day", "start": start, "limit": PAGE_LIMIT}
            feed = settings.alpaca_bars_feed
            try:
                rows = _batch(client, STOCKS_BARS_URL, equities, params, feed)
            except httpx.HTTPStatusError:
                fallback = settings.alpaca_market_data_feed
                if feed == fallback:
                    raise
                logger.warning(
                    "bars feed %s unavailable; falling back to %s — volume will be "
                    "venue-partial, so liquidity screens read low",
                    feed,
                    fallback,
                )
                rows = _batch(client, STOCKS_BARS_URL, equities, params, fallback)
            out.update(_to_frame(rows))
        if options:
            # The options feed has no consolidated/indicative choice to fall back
            # on, and its history is short (a new contract has weeks of bars), so
            # nothing here can feed VaR — only the name and the mark. A failure
            # here must never cost the equity history that is already in hand.
            try:
                rows = _batch(
                    client,
                    OPTIONS_BARS_URL,
                    options,
                    {"timeframe": "1Day", "start": start, "limit": PAGE_LIMIT},
                )
            except Exception as exc:  # noqa: BLE001 — options are the optional leg
                logger.warning(
                    "options bars unavailable for %s: %s", ", ".join(options), exc
                )
            else:
                out.update(_to_frame(rows))
        if crypto:
            rows = _pages(
                client,
                CRYPTO_BARS_URL,
                {
                    "symbols": ",".join(crypto),
                    "timeframe": "1Day",
                    "start": start,
                    "limit": PAGE_LIMIT,
                },
            )
            out.update(_to_frame(rows))
    return out


_cache = TTLCache(default_ttl=BARS_TTL)


def real_bars_enabled() -> bool:
    """Single seam for "use real data", so tests patch one function."""
    return get_settings().use_real_bars


def bar_symbol(symbol: str, asset_class: str | None = None) -> str:
    """Map a broker position symbol onto the market-data symbol.

    Alpaca reports crypto positions without the slash ("ETHUSD") while the bars
    API and the tradable universe use "ETH/USD". Everything that compares a
    holding against a proposal has to agree on one convention.
    """
    if "/" in symbol:
        return symbol
    if (asset_class or "").lower() == "crypto" and symbol.endswith("USD"):
        return f"{symbol[:-3]}/USD"
    return symbol


def _frames(symbols: list[str], days: int = LOOKBACK_DAYS) -> dict[str, pd.DataFrame]:
    """Cached OHLCV frames. Symbols the provider cannot answer are just absent."""
    if not symbols:
        return {}
    key = "bars:" + ",".join(sorted(symbols))

    def factory() -> dict[str, pd.DataFrame]:
        try:
            return _fetch(list(symbols), days)
        except Exception as exc:  # noqa: BLE001 — callers fall back to synthetic
            logger.warning("Alpaca bars unavailable for %s: %s", ",".join(symbols), exc)
            return {}

    frames = _cache.get_or_set(key, factory)
    if len(symbols) > 1:
        # A batched answer is also the answer to each per-symbol question:
        # `closes_for(sym)` asks `_frames([sym])`, and without this the
        # analyst's loop over the universe re-requested every symbol one at a
        # time — 47 round trips for data the batch had already paid for.
        for symbol, frame in frames.items():
            _cache.set("bars:" + symbol, {symbol: frame})
    return frames


def frames_for(symbols: list[str], days: int = LOOKBACK_DAYS) -> dict[str, pd.DataFrame]:
    """Cached OHLCV frames for several symbols, fetched in one batched request."""
    return _frames(symbols, days)


def intraday_frame(symbol: str, timeframe: str = "5Min", days: int = 5):
    """Intraday OHLCV from Alpaca bars, or None.

    Daily frames normalise the index to the calendar date; intraday keeps the
    bar's own UTC timestamp, so it builds its frame directly. Cached briefly
    (the chart refetches to pick up new bars) and never raises: a missing
    chart is better than a dead screen.
    """
    if not symbol:
        return None

    def fetch():
        settings = get_settings()
        if not settings.alpaca_api_key.strip():
            return None
        start = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        crypto = "/" in symbol
        url = CRYPTO_BARS_URL if crypto else STOCKS_BARS_URL
        params = {"symbols": symbol, "timeframe": timeframe, "start": start, "limit": PAGE_LIMIT}
        try:
            with httpx.Client(timeout=25.0, headers=_headers()) as client:
                if crypto:
                    rows = _pages(client, url, params)
                else:
                    feed = settings.alpaca_bars_feed
                    try:
                        rows = _pages(client, url, {**params, "feed": feed})
                    except httpx.HTTPStatusError:
                        fallback = settings.alpaca_market_data_feed
                        if feed == fallback:
                            raise
                        rows = _pages(client, url, {**params, "feed": fallback})
        except Exception as exc:  # noqa: BLE001 — a chart fallback, never a crash
            logger.warning("intraday bars unavailable for %s: %s", symbol, exc)
            return None
        bars = rows.get(symbol) or next(iter(rows.values()), [])
        if not bars:
            return None
        index = pd.to_datetime([bar["t"] for bar in bars], utc=True).tz_convert(None)
        frame = pd.DataFrame(
            {
                "open": [float(bar["o"]) for bar in bars],
                "high": [float(bar["h"]) for bar in bars],
                "low": [float(bar["l"]) for bar in bars],
                "close": [float(bar["c"]) for bar in bars],
                "volume": [float(bar.get("v") or 0.0) for bar in bars],
            },
            index=index,
        )
        return frame[~frame.index.duplicated(keep="last")].sort_index()

    return _cache.get_or_set(f"intraday:{symbol}:{timeframe}:{days}", fetch, ttl=30.0)


def daily_closes(symbols: list[str], days: int = LOOKBACK_DAYS) -> dict[str, pd.Series]:
    """Cached daily closes derived from the cached frames."""
    return {symbol: frame["close"] for symbol, frame in _frames(symbols, days).items()}


def closes_for(symbol: str) -> pd.Series | None:
    """Real closes for one symbol, or None when they are unavailable."""
    series = daily_closes([symbol]).get(symbol)
    if series is None or len(series) < 60:
        return None
    return series


def frame_for(symbol: str) -> pd.DataFrame | None:
    """Real OHLCV for one symbol, or None when unavailable.

    The backtester and vol surface need high/low as well as close, so they take
    the frame rather than the close series.
    """
    frame = _frames([symbol]).get(symbol)
    if frame is None or len(frame) < 60:
        return None
    return frame
