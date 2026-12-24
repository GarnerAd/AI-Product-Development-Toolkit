"""Unit tests for the MarketAnalystAgent (deterministic, offline)."""
from __future__ import annotations

import pytest

import app.agents.market_analyst as market_analyst
from app.agents.market_analyst import MarketAnalystAgent
from app.services.market_data import fallback


def test_analyst_produces_valid_report() -> None:
    report = MarketAnalystAgent().analyze()
    assert report.regime
    assert 0.0 <= report.risk_on <= 1.0
    assert 0.0 <= report.trending <= 1.0
    assert report.vol_level in {"low", "moderate", "high"}
    assert len(report.sector_strength) >= 3
    # The whole tradable universe is shortlisted; the backtest gate is what
    # decides, so truncating here would hide eligible symbols from it.
    assert len(report.watchlist) >= 8
    assert all(c.sector for c in report.watchlist)


def test_watchlist_covers_every_tradable_symbol() -> None:
    from app.services import universe

    report = MarketAnalystAgent().analyze()

    assert {c.symbol for c in report.watchlist} == {s for s, _ in universe.TRADABLE}


def test_analyst_is_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    """With sentiment held fixed, the whole report is reproducible.

    Sentiment is pinned because it comes from an LLM: its prose lands in
    `rationale` and its tone in each watchlist `reason`, so two real calls can
    differ. That is display text only — `decision.py` ignores the report
    entirely — so the numbers below must not move.
    """
    monkeypatch.setattr(
        market_analyst,
        "sentiment_summary",
        lambda headlines: {"tone": "neutral", "summary": "stub"},
    )

    a = MarketAnalystAgent().analyze()
    b = MarketAnalystAgent().analyze()

    assert a.model_dump() == b.model_dump()


def test_analyst_watchlist_is_ranked() -> None:
    report = MarketAnalystAgent().analyze()
    scores = [c.score for c in report.watchlist]
    assert scores == sorted(scores, reverse=True)


def test_analyst_uses_injected_news_source(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def _capture(headlines: list[str]) -> dict:
        seen.append(headlines)
        return {"tone": "neutral", "summary": "stub"}

    monkeypatch.setattr(market_analyst, "sentiment_summary", _capture)

    MarketAnalystAgent(news_source=lambda: ["headline one", "headline two"]).analyze()

    assert seen == [["headline one", "headline two"]]


def test_live_headlines_falls_back_when_feeds_unreachable() -> None:
    """conftest's autouse fixture makes every RSS feed look unreachable."""
    headlines = market_analyst.live_headlines(5)

    assert headlines == [item.headline for item in fallback.synthetic_news(5)]


def test_live_headlines_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.market_data.news_client as news_module

    calls = {"n": 0}

    class _Feed:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def headlines(self, count: int = 10, feeds=None) -> list:
            calls["n"] += 1
            return [type("Item", (), {"headline": f"live {i}"})() for i in range(count)]

    monkeypatch.setattr(news_module, "NewsClient", _Feed)
    monkeypatch.setattr(market_analyst, "_news_cache", None)

    first = market_analyst.live_headlines(3)
    second = market_analyst.live_headlines(3)

    assert calls["n"] == 1, "headlines should be fetched once per TTL"
    assert first == second == ["live 0", "live 1", "live 2"]


def test_live_headlines_refetch_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.market_data.news_client as news_module

    calls = {"n": 0}

    class _Feed:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def headlines(self, count: int = 10, feeds=None) -> list:
            calls["n"] += 1
            return [type("Item", (), {"headline": f"batch {calls['n']}"})() for _ in range(count)]

    monkeypatch.setattr(news_module, "NewsClient", _Feed)
    monkeypatch.setattr(market_analyst, "_news_cache", None)
    monkeypatch.setattr(market_analyst, "_HEADLINE_TTL", 0.0)

    first = market_analyst.live_headlines(1)
    second = market_analyst.live_headlines(1)

    assert calls["n"] == 2
    assert first != second


def test_live_headlines_restricts_to_market_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """General news makes keyword sentiment meaningless, so feeds are filtered."""
    import app.services.market_data.news_client as news_module

    seen: list = []

    class _Feed:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def headlines(self, count: int = 10, feeds=None) -> list:
            seen.append(feeds)
            return [type("Item", (), {"headline": "stocks rise on earnings"})()]

    monkeypatch.setattr(news_module, "NewsClient", _Feed)
    monkeypatch.setattr(market_analyst, "_news_cache", None)

    market_analyst.live_headlines(1)

    assert seen == [news_module.MARKET_FEEDS]


def test_analyst_reads_cross_asset_context() -> None:
    """Phase 16: the analyst surfaces sovereign inversions, macro prints, and
    per-symbol scorecards from the cross-asset providers (deterministic)."""
    report = MarketAnalystAgent().analyze()

    # The mock sovereign provider has inverted 2s10s curves, and they flow through.
    assert report.sovereign_inversions, "expected inverted sovereign curves"
    # A scorecard for every shortlisted symbol, each a valid label.
    assert {c.symbol for c in report.watchlist} <= set(report.equity_scorecards)
    assert set(report.equity_scorecards.values()) <= {"strong", "fair", "weak"}
    # macro_signals is always a dict — populated when FRED is keyed, empty offline.
    assert isinstance(report.macro_signals, dict)


# --- per-symbol Alpaca headlines --------------------------------------------


def test_analyst_scores_alpaca_headlines_per_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tagged Alpaca rows reach the scorer even when the RSS batch is empty."""
    monkeypatch.setattr(
        market_analyst,
        "sentiment_summary",
        lambda headlines: {"tone": "neutral", "summary": "stub"},
    )

    agent = MarketAnalystAgent(
        news_source=lambda: [],
        symbol_news_source=lambda symbols: {
            "AAPL": ["Apple beats estimates and raises guidance"],
            "NVDA": ["Nvidia shares plunge after downgrade"],
        },
    )
    report = agent.analyze()

    assert report.news_scores["AAPL"] > 0
    assert report.news_scores["NVDA"] < 0


def test_analyst_survives_a_broken_symbol_news_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Per-symbol news is an extra feed: a failure leaves the RSS batch scoring."""

    def boom(symbols):
        raise RuntimeError("alpaca unreachable")

    monkeypatch.setattr(
        market_analyst,
        "sentiment_summary",
        lambda headlines: {"tone": "neutral", "summary": "stub"},
    )
    report = MarketAnalystAgent(
        news_source=lambda: ["Apple beats estimates"],
        symbol_news_source=boom,
    ).analyze()

    assert report.news_scores["AAPL"] > 0


def test_symbol_headlines_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.market_data import equity_research

    calls = {"n": 0}

    def _batch(symbols, limit=50):
        calls["n"] += 1
        return {"AAPL": [f"headline {calls['n']}"]}

    monkeypatch.setattr(equity_research, "news_batch", _batch)
    monkeypatch.setattr(market_analyst, "_symbol_news_cache", {})

    first = market_analyst.symbol_headlines(["AAPL", "MSFT"])
    second = market_analyst.symbol_headlines(["AAPL", "MSFT"])

    assert calls["n"] == 1, "one request per shortlist per TTL"
    assert first == second == {"AAPL": ["headline 1"]}


def test_symbol_headlines_are_empty_without_keys() -> None:
    """conftest strips the Alpaca keys, so the feed degrades to `{}`."""
    assert market_analyst.symbol_headlines(["ZZZZ"]) == {}