"""MarketAnalystAgent — HMM regime, sector strength, and watchlist.

Inputs (fetched via the deterministic universe + news source): price/volume
data, volatility, and headlines. Outputs an `AnalystReport`: market regime
(risk-on/off, trending/ranging, vol level), sector strength ranking, and a
watchlist of candidate tickers with reasons. HMM labels are produced by
hmmlearn; a lightweight mean/vol fallback keeps the agent deterministic offline.
"""
from __future__ import annotations

import time

import numpy as np

from ..schemas.agent import AgentRole, AnalystReport, WatchCandidate
from ..services import universe
from ..services.indicators.technical import momentum, rsi
from ..services.llm.deepseek import sentiment_summary
from ..services.regime.hmm import detect_regime
from .base import BaseAgent

# Headlines are refetched at most once per TTL, so a single loop run does not
# hit every RSS endpoint and repeated calls inside one run agree with each other.
_HEADLINE_TTL = 300.0
_news_cache: tuple[float, list[str]] | None = None


def live_headlines(count: int = 12) -> list[str]:
    """Recent headlines from RSS, cached, degrading to synthetic data offline.

    `NewsClient` raises `ProviderUnavailable` when no feed is reachable; the
    deterministic synthetic headlines are used in that case so the agent still
    produces a stable report without network access.
    """
    global _news_cache
    now = time.monotonic()
    if _news_cache is not None and now - _news_cache[0] < _HEADLINE_TTL:
        return _news_cache[1][:count]

    # Imported lazily: tests substitute an offline NewsClient, and the market
    # data package pulls in provider machinery we do not need at import time.
    from ..services.market_data import fallback
    from ..services.market_data.news_client import MARKET_FEEDS, NewsClient
    from ..services.market_data.yfinance_client import ProviderUnavailable

    try:
        # Market outlets only: general news makes keyword sentiment meaningless.
        feed = NewsClient(timeout=8.0)
        headlines = [item.headline for item in feed.headlines(count, feeds=MARKET_FEEDS)]
    except ProviderUnavailable:
        headlines = [item.headline for item in fallback.synthetic_news(count)]

    _news_cache = (now, headlines)
    return headlines[:count]


# Overridable default: tests patch the offline NewsClient instead, but keeping
# the source injectable means an explicit alternative never needs a rewrite here.
DEFAULT_NEWS_SOURCE = live_headlines

# Per-symbol Alpaca headlines: one request covers the whole shortlist, cached
# for the same TTL as the RSS batch so a loop run does not refetch them.
_symbol_news_cache: dict[tuple[str, ...], tuple[float, dict[str, list[str]]]] = {}


def symbol_headlines(symbols) -> dict[str, list[str]]:
    """Per-symbol headlines from Alpaca's news feed, cached, `{}` offline.

    `equity_research.news_batch` already turns a missing key or a failed request
    into `{}`; the guard here only covers an import problem, because per-symbol
    news is an addition to the RSS batch and must never halt the loop.
    """
    key = tuple(symbols)
    if not key:
        return {}
    now = time.monotonic()
    hit = _symbol_news_cache.get(key)
    if hit is not None and now - hit[0] < _HEADLINE_TTL:
        return hit[1]

    try:
        from ..services.market_data import equity_research

        batch = equity_research.news_batch(list(key))
    except Exception:  # noqa: BLE001 — the broad RSS batch is still available
        batch = {}

    if len(_symbol_news_cache) > 8:  # one key per universe shape; bound the dict
        _symbol_news_cache.clear()
    _symbol_news_cache[key] = (now, batch)
    return batch


DEFAULT_SYMBOL_NEWS_SOURCE = symbol_headlines


class MarketAnalystAgent(BaseAgent):
    role = AgentRole.ANALYST

    def __init__(self, news_source=None, symbol_news_source=None) -> None:
        super().__init__("MarketAnalystAgent")
        # Live RSS headlines by default; `live_headlines` already falls back to
        # synthetic data when no feed is reachable, and `news_source` stays
        # injectable for tests and offline runs.
        self.news_source = news_source or DEFAULT_NEWS_SOURCE
        # Tagged Alpaca headlines per symbol; `{}` when unkeyed or unreachable,
        # which leaves the RSS batch as the whole evidence base — exactly what
        # the scorer saw before the per-symbol feed existed.
        self.symbol_news_source = symbol_news_source or DEFAULT_SYMBOL_NEWS_SOURCE

    def _macro_context(self, top: list[tuple[str, str, float, float, float]]) -> tuple[list[str], dict[str, float], dict[str, str]]:
        """Cross-asset context the analyst reads each loop.

        sovereign_inversions — countries with an inverted 2s10s curve (mock provider
        now; a paid ratings/yield feed drops in behind it). macro_signals — latest key
        macro prints (FRED when keyed, empty offline). equity_scorecards — weak/fair/strong
        per watchlist symbol; an offline proxy for the Phase 13 yfinance scorecard.
        """
        inversions: list[str] = []
        try:
            from ..services.market_data.sovereign_bonds import get_sovereign_provider

            rows = get_sovereign_provider().list_sovereigns().rows
            inversions = [r.country for r in rows if r.curve_inverted]
        except Exception:  # noqa: BLE001 — cross-asset context must not halt the loop
            inversions = []

        signals: dict[str, float] = {}
        try:
            from ..services.market_data.provider import get_provider

            macro = get_provider().macro()
            signals = {
                m.name: round(m.value, 3)
                for m in macro["series"]
                if m.available and m.value is not None
            }
        except Exception:  # noqa: BLE001
            signals = {}

        scorecards: dict[str, str] = {}
        for symbol, _sector, _score, mom, rsi_v in top:
            if rsi_v > 78 or mom < -0.02:
                label = "weak"
            elif rsi_v < 68 and mom > 0.01:
                label = "strong"
            else:
                label = "fair"
            scorecards[symbol] = label

        return inversions, signals, scorecards

    def analyze(self, market=None) -> AnalystReport:  # noqa: ARG002 — data is fetched internally
        # 1. Regime from the broad-market return series.
        market_returns = universe.market_index_returns().to_numpy()
        regime = detect_regime(market_returns)

        vol_level = regime["vol_level"]
        risk_on = float(regime["risk_on"])
        trending = float(regime["trending"])

        # 2. Sector strength from sector ETFs (momentum).
        sector_strength: dict[str, float] = {}
        for name, etf in universe.SECTOR_ETFS.items():
            close = universe.close_series(etf)
            mom = float(momentum(close, 63).iloc[-1]) if len(close) > 63 else 0.0
            sector_strength[name] = round(float(np.clip(0.5 + mom * 10.0, 0.0, 1.0)), 3)

        # 3. Watchlist: rank the tradable universe by momentum (strict rank, no
        # saturation). Crypto is included because it is the only instrument
        # class that moves at the weekend.
        scored: list[tuple[str, str, float, float]] = []
        for symbol, sector in universe.TRADABLE:
            close = universe.close_series(symbol)
            mom = float(momentum(close, 63).iloc[-1]) if len(close) > 63 else 0.0
            r = float(rsi(close, 14).iloc[-1]) if len(close) > 20 else 50.0
            scored.append((symbol, sector, mom, r))

        scored.sort(key=lambda t: -t[2])  # descending momentum

        # Shortlist the entire tradable universe. Ranking first and then cutting
        # to a top-N meant a symbol could be excluded before the backtest gate
        # ever saw it — JNJ cleared the gate while sitting outside the top eight.
        # The gate is the thing that decides; the ranking only orders the list.
        shortlist = scored
        top: list[tuple[str, str, float, float, float]] = []
        for i, (symbol, sector, mom, r) in enumerate(shortlist):
            score = round(1.0 - i / max(len(shortlist) - 1, 1), 3)
            top.append((symbol, sector, score, mom, r))

        # 4. News sentiment summary + per-symbol scores. The summary is the
        # narrative the dashboard shows; the scores are the part that can
        # actually veto or size a trade.
        headlines = self.news_source()
        sentiment = sentiment_summary(headlines)
        from ..services.market_data.news_signal import signals as news_signals

        names = [row[0] for row in shortlist]
        # Alpaca tags each story with the tickers it is about, so those rows
        # reach the scorer even when the headline never spells the ticker or the
        # company out — `signals` scores tagged rows directly instead of
        # flattening them into the alias-matched pool. Crypto pairs return
        # nothing from Alpaca's news feed, so they are not sent; they still
        # score through the RSS batch's alias text.
        try:
            tagged = self.symbol_news_source([n for n in names if "/" not in n]) or {}
        except Exception:  # noqa: BLE001 — per-symbol news must not halt the loop
            tagged = {}
        pool = list(dict.fromkeys(headlines))
        news_scores, news_flags = news_signals(pool, names, tagged=tagged)

        watchlist = [
            WatchCandidate(
                symbol=symbol,
                sector=sector,
                reason=f"mom {mom:.1%} · RSI {r:.0f} · {sentiment['tone']}",
                score=round(score, 3),
            )
            for symbol, sector, score, mom, r in top
        ]

        regime_str = f"{'risk-on' if risk_on >= 0.5 else 'risk-off'} · {'trending' if trending >= 0.5 else 'ranging'} · {vol_level} vol"
        inversions, macro_signals, scorecards = self._macro_context(top)
        return AnalystReport(
            regime=regime_str,
            risk_on=risk_on,
            trending=trending,
            vol_level=vol_level,
            sector_strength=sector_strength,
            watchlist=watchlist,
            rationale=sentiment["summary"],
            sovereign_inversions=inversions,
            macro_signals=macro_signals,
            equity_scorecards=scorecards,
            news_scores=news_scores,
            news_flags=news_flags,
            headlines=list(headlines)[:12],
        )