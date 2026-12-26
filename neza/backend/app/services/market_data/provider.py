"""Market data orchestrator.

`MarketDataProvider` is the single entry point the API and WebSocket use. It
fetches daily history once per ticker batch, caches it, and always returns
populated Pydantic models: live data when reachable, deterministic synthetic
data otherwise. Pure computation helpers re-exported from `.metrics` are shared
by both paths and unit-tested in isolation.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from functools import lru_cache
from pathlib import Path

import pandas as pd

from ...config import get_settings
from ...schemas.market import (
    CommodityQuote,
    CryptoQuote,
    FxQuote,
    IndexQuote,
    MacroSeries,
    MarketOverview,
    MarketPulse,
    NewsItem,
    PulseComponents,
    RegionTile,
    SessionState,
    TickerChip,
    Timeframe,
    YieldPoint,
)
from . import fallback
from .alpaca_stream import get_live_quote_cache
from .cache import TTLCache
from .calendar import market_sessions
from .crypto_stream import get_crypto_quote_cache
from .fred_client import FredClient
from .metrics import (  # re-exported for tests
    bps_change,
    pct_change,
    pulse_components,
    regime_for,
    risk_pulse,
    smoothed_score,
)
from .news_client import NewsClient
from .universes import (
    CHIPS,
    COMMODITIES,
    CRYPTO,
    CRYPTO_CHIPS,
    CURVE,
    CURVE_FRED,
    FX,
    INDICES,
    MACRO,
    REGIONS,
    _TENOR_ORDER,
)
from .yfinance_client import ProviderUnavailable, YfClient

__all__ = [
    "MarketDataProvider",
    "get_provider",
    "pct_change",
    "bps_change",
    "risk_pulse",
    "pulse_components",
]

logger = logging.getLogger(__name__)

# Last successful close series, replayed when the provider is throttled or
# offline. Stale real prices beat fabricated ones on a trading terminal.
# NEZA_CACHE_DIR points this at a persistent volume so the snapshot survives
# container restarts; without it, a restart starts cold and re-hits the rate limit.
_SNAPSHOT_PATH = (
    Path(os.environ["NEZA_CACHE_DIR"]) / "market_closes.json"
    if os.environ.get("NEZA_CACHE_DIR")
    else Path(__file__).resolve().parents[3] / ".cache" / "market_closes.json"
)

# Daily bars gain one row per session and the prices the dashboard moves on come
# from the Alpaca stream, so refetching the whole 51-symbol batch every fifteen
# minutes spent Yahoo budget for nothing and kept the IP inside the limiter's
# penalty window. A live answer is now good for hours.
CLOSES_TTL = 6 * 3600.0
# The opposite case: a throttled or synthetic answer must be retried soon, or a
# single rate-limited cycle would pin the panel to the stale snapshot until the
# long TTL expires — hours after Yahoo has forgiven the IP.
DEGRADED_TTL = 120.0


def closes_ttl(source: str) -> float:
    """How long a close series may be served before the provider is asked again."""
    return CLOSES_TTL if source == "live" else DEGRADED_TTL


class MarketDataProvider:
    """Composes raw clients + fallback, exposes ready-to-serve data."""

    def __init__(
        self,
        yf_client: YfClient | None = None,
        fred_client: FredClient | None = None,
        news_client: NewsClient | None = None,
    ) -> None:
        settings = get_settings()
        self.cache = TTLCache(default_ttl=CLOSES_TTL)
        self.yf = yf_client or YfClient(timeout=12)
        self.fred = fred_client or FredClient(settings.fred_api_key)
        self.news_client = news_client or NewsClient(timeout=5.0)

    def _series(self, tickers: list[str]) -> tuple[dict[str, pd.Series], str]:
        """Return {ticker: close series} plus the source that produced it.

        Source is ``"live"`` when the provider answered, ``"cached"`` when the
        last good snapshot is replayed, and ``"fallback"`` when only synthetic
        data is available.
        """
        key = "closes:" + ",".join(sorted(tickers))

        def factory() -> tuple[dict[str, pd.Series], str]:
            live: dict[str, pd.Series] = {}
            try:
                live = self.yf.closes(tickers, period="1y")
            except ProviderUnavailable as exc:
                # Visible in the logs so a silent drop to synthetic data is
                # diagnosable rather than looking like real market prices.
                logger.warning("market data unavailable, serving cached/synthetic series: %s", exc)
                live = {}

            result: dict[str, pd.Series] = {}
            for t in tickers:
                series = live.get(t)
                if series is not None and len(series.dropna()) >= 2:
                    result[t] = series.dropna()

            if result:
                # Persist before padding with synthetic values so the snapshot
                # only ever holds real prices.
                self._save_snapshot(result)
                for t in tickers:
                    result.setdefault(t, fallback.synthetic_close(t))
                return result, "live"

            cached = self._load_snapshot()
            usable = {t: cached[t] for t in tickers if t in cached and len(cached[t]) >= 2}
            if usable:
                logger.warning("serving stale market snapshot for %d/%d symbols", len(usable), len(tickers))
                return {t: usable[t] if t in usable else fallback.synthetic_close(t) for t in tickers}, "cached"

            return {t: fallback.synthetic_close(t) for t in tickers}, "fallback"

        hit = self.cache.get(key)
        if hit is not None:
            return hit

        result = factory()
        # Live answers are kept for hours, throttled ones are retried shortly:
        # how long to hold a series depends on which one this is.
        self.cache.set(key, result, ttl=closes_ttl(result[1]))
        return result

    @staticmethod
    def _save_snapshot(series: dict[str, pd.Series]) -> None:
        """Atomically persist live close series, merged over the existing snapshot.

        Merging (rather than overwriting) matters: each request fetches only a
        subset of tickers, so overwriting would drop every symbol not in the
        latest batch and leave the throttled fallback with almost nothing.
        """
        try:
            payload = {
                ticker: {
                    "dates": [stamp.isoformat() for stamp in points.index],
                    "closes": [float(value) for value in points.to_numpy()],
                }
                for ticker, points in series.items()
                if len(points)
            }
            if not payload:
                return
            # Keep previously saved symbols; fresh data for a ticker wins.
            merged = {**MarketDataProvider._read_raw_snapshot(), **payload}
            _SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _SNAPSHOT_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(merged), encoding="utf-8")
            tmp.replace(_SNAPSHOT_PATH)
        except Exception:  # noqa: BLE001 — caching must never break a request
            logger.warning("could not persist market snapshot", exc_info=True)

    @staticmethod
    def _read_raw_snapshot() -> dict:
        try:
            return json.loads(_SNAPSHOT_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — missing/corrupt means start fresh
            return {}

    @staticmethod
    def _load_snapshot() -> dict[str, pd.Series]:
        """Load the last persisted snapshot, or an empty map if unusable."""
        try:
            raw = json.loads(_SNAPSHOT_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — missing/corrupt cache just means no cache
            return {}

        out: dict[str, pd.Series] = {}
        for ticker, row in raw.items():
            try:
                out[ticker] = pd.Series(
                    row["closes"], index=pd.to_datetime(row["dates"]), dtype="float64"
                )
            except Exception:  # noqa: BLE001
                continue
        return out

    def overview(self, timeframe: Timeframe) -> MarketOverview:
        tickers = (
            [inst for _, _, inst in REGIONS]
            + [sym for sym, _, _ in INDICES]
            + [sym for _, sym in FX]
            + [sym for sym, _ in COMMODITIES]
            + [sym for sym, _ in CRYPTO]
        )
        series, source = self._series(tickers)

        heatmap = [
            RegionTile(
                region=r, name=n, instrument=i,
                change_pct=pct_change(series[i], timeframe) or 0.0,
            )
            for r, n, i in REGIONS
        ]

        indices: list[IndexQuote] = []
        for symbol, name, unit in INDICES:
            s = series[symbol]
            change = bps_change(s, timeframe) if unit == "bps" else pct_change(s, timeframe)
            indices.append(
                IndexQuote(
                    symbol=symbol,
                    name=name,
                    value=round(float(s.iloc[-1]), 4 if unit == "bps" else 2),
                    change=change or 0.0,
                    unit=unit,
                )
            )

        fx = [
            FxQuote(
                pair=p, symbol=sym,
                rate=round(float(series[sym].iloc[-1]), 4),
                change_pct=pct_change(series[sym], timeframe) or 0.0,
            )
            for p, sym in FX
        ]

        commodities = [
            CommodityQuote(
                symbol=sym, name=n,
                price=round(float(series[sym].iloc[-1]), 2),
                change_pct=pct_change(series[sym], timeframe) or 0.0,
            )
            for sym, n in COMMODITIES
        ]

        crypto: list[CryptoQuote] = []
        for sym, name in CRYPTO:
            s = series[sym]
            price = float(s.iloc[-1])
            # Sub-$10 coins need more precision than majors like BTC.
            crypto.append(
                CryptoQuote(
                    symbol=sym,
                    name=name,
                    price=round(price, 4 if price < 10 else 2),
                    change_pct=pct_change(s, timeframe) or 0.0,
                )
            )

        score, regime, sparkline = risk_pulse(series["SPY"], series["^VIX"], series["^TNX"])
        # The daily score saturates on one session; carry a 5-day mean alongside
        # so the card can show whether the headline regime is a blip.
        score_5d = smoothed_score(sparkline)
        terms = pulse_components(series["SPY"], series["^VIX"], series["^TNX"])

        return MarketOverview(
            timeframe=timeframe,
            as_of=dt.datetime.now(dt.timezone.utc).isoformat(),
            source=source,
            heatmap=heatmap,
            pulse=MarketPulse(
                score=round(score, 1),
                regime=regime,
                sparkline=sparkline,
                score_5d=score_5d,
                regime_5d=regime_for(score_5d),
                components=PulseComponents(**terms) if terms else None,
            ),
            indices=indices,
            fx=fx,
            commodities=commodities,
            crypto=crypto,
        )

    @staticmethod
    def _change_bps(values) -> float | None:
        """Basis-point change between the last two *distinct* observations.

        FRED carries the previous value forward across weekends and holidays, so
        the final two rows are routinely identical. Reporting that as 0.0 bp says
        "flat session" when the truth is "no new print".
        """
        series = [float(v) for v in values if v is not None]
        if len(series) < 2:
            return None
        latest = series[-1]
        for prior in reversed(series[:-1]):
            if prior != latest:
                return round((latest - prior) * 100.0, 2)
        return None

    def _fred_tenor(self, tenor: str) -> YieldPoint | None:
        sid = CURVE_FRED.get(tenor)
        if not sid:
            return None
        try:
            s = self.fred.series(sid)
        except ProviderUnavailable:
            return None
        if len(s) < 2:
            return None
        return YieldPoint(
            tenor=tenor,
            yield_pct=round(float(s.iloc[-1]), 3),
            change_bps=self._change_bps(s.to_numpy()),
            source="fred",
            as_of=str(s.index[-1].date()),
        )

    def _yahoo_tenor(self, tenor: str, sym: str, series: dict, provider_source: str) -> YieldPoint | None:
        s = series.get(sym)
        if s is None or len(s) < 2:
            return None
        return YieldPoint(
            tenor=tenor,
            yield_pct=round(float(s.iloc[-1]), 3),
            change_bps=self._change_bps(s.to_numpy()),
            # "cached" means the last good snapshot was replayed, so the point is
            # dated, and the card should say so rather than imply it is live.
            source=provider_source if provider_source == "cached" else "yfinance",
            as_of=str(s.index[-1].date()),
        )

    def sovereign(self) -> dict:
        """Six-tenor curve, FRED first with a per-tenor yahoo fallback.

        FRED is preferred because every tenor arrives with the same observation
        date. Mixing sources silently produced a 5Y sitting between the 2Y and
        7Y, which is a data seam rather than a market shape.
        """
        yahoo_symbols = dict(CURVE)
        yahoo_series, series_source = self._series(list(yahoo_symbols.values()))

        points: list[YieldPoint] = []
        for tenor in _TENOR_ORDER:
            point = self._fred_tenor(tenor) if self.fred.enabled else None
            if point is None:
                sym = yahoo_symbols.get(tenor)
                if sym:
                    point = self._yahoo_tenor(tenor, sym, yahoo_series, series_source)
            if point is not None:
                points.append(point)

        points.sort(key=lambda p: _TENOR_ORDER.get(p.tenor, 99))
        dates = sorted({p.as_of for p in points if p.as_of})
        sources = {p.source for p in points if p.source}

        return {
            "curve": [p.model_dump() for p in points],
            "source": series_source,
            "fred_available": self.fred.enabled,
            "as_of": dates[-1] if dates else None,
            "mixed_sources": len(sources) > 1,
            "sources": sorted(sources),
        }

    def macro(self) -> dict:
        out: list[MacroSeries] = []
        for sid, name, unit, kind in MACRO:
            entry = MacroSeries(series_id=sid, name=name, unit=unit, available=False)
            if self.fred.enabled:
                try:
                    s = self.fred.series(sid)
                    value = float(s.iloc[-1])
                    change_pct = None
                    if kind == "yoy" and len(s) >= 13:  # monthly series
                        change_pct = round((value / float(s.iloc[-13]) - 1.0) * 100.0, 2)
                    # Prior-observation delta in the series' own units. Reuses the
                    # carried-forward distinction: identical values mean "no new
                    # print", not "unchanged".
                    change_abs = None
                    if len(s) >= 2:
                        prior = float(s.iloc[-2])
                        if prior != value:
                            change_abs = round(value - prior, 3)
                    entry = MacroSeries(
                        series_id=sid,
                        name=name,
                        value=round(value, 3),
                        unit=unit,
                        change_pct=change_pct,
                        change_abs=change_abs,
                        as_of=str(s.index[-1].date()),
                        available=True,
                    )
                except ProviderUnavailable:
                    pass
            out.append(entry)
        return {"series": [m.model_dump() for m in out], "fred_available": self.fred.enabled}

    def ticker_chips(self) -> list[TickerChip]:
        """Equity chips followed by crypto chips.

        Crypto is appended because it is the only thing that ticks outside US
        market hours; each symbol falls back to its daily close when its stream
        is offline, so the tape never goes blank.
        """
        equity_symbols = [sym for _, _, sym in CHIPS]
        crypto_symbols = [sym for _, _, sym in CRYPTO_CHIPS]
        series, _ = self._series(equity_symbols + crypto_symbols)
        live_quotes = get_live_quote_cache().snapshot()
        crypto_quotes = get_crypto_quote_cache().snapshot()

        chips: list[TickerChip] = []
        for display, name, sym in CHIPS:
            s = series[sym]
            quote = live_quotes.get(display)
            chips.append(
                TickerChip(
                    symbol=display,
                    name=name,
                    price=round(quote.price if quote else float(s.iloc[-1]), 2),
                    change_pct=quote.change_pct if quote else (pct_change(s, Timeframe.D1) or 0.0),
                    as_of=quote.updated_at if quote else None,
                )
            )

        for display, name, sym in CRYPTO_CHIPS:
            s = series[sym]
            quote = crypto_quotes.get(display)
            price = quote.price if quote else float(s.iloc[-1])
            # Sub-$10 pairs need more precision than BTC at five figures.
            chips.append(
                TickerChip(
                    symbol=display,
                    name=name,
                    price=round(price, 2 if price >= 10 else 4),
                    change_pct=quote.change_pct if quote else (pct_change(s, Timeframe.D1) or 0.0),
                    as_of=quote.updated_at if quote else None,
                )
            )
        return chips

    def news(self, count: int = 10) -> list[NewsItem]:
        # A cold RSS sweep of every feed takes ~18s on first boot; the shell
        # polls this every minute and the analyst asks for headlines too, so
        # one sweep is cached briefly and every caller slices the same list.
        def fetch() -> list[NewsItem]:
            try:
                return self.news_client.headlines(max(count, 20))
            except ProviderUnavailable:
                return fallback.synthetic_news(max(count, 20))

        items = self.cache.get_or_set("news:wire", fetch, ttl=60.0)
        return items[:count]

    def sessions(self) -> list[SessionState]:
        return market_sessions()


@lru_cache
def get_provider() -> MarketDataProvider:
    """Process-wide cached provider singleton."""
    return MarketDataProvider()