"""Unit tests for the per-symbol news scorer (offline, deterministic)."""
from __future__ import annotations

import pytest

from app.services.market_data import news_signal


def test_bullish_headline_scores_positive() -> None:
    scores, _ = news_signal.signals(["Apple beats estimates and raises guidance"], ["AAPL"])
    assert scores["AAPL"] > 0


def test_bearish_headline_scores_negative() -> None:
    scores, _ = news_signal.signals(["Apple plunges after a downgrade"], ["AAPL"])
    assert scores["AAPL"] < 0


def test_score_normalises_by_volume_of_mentions() -> None:
    """The score is keyword-count normalised, not a per-headline average.

    "beats" also fires "beat", so the first headline has 5 bullish words
    (beat, beats, win, wins, partnership) and the second has 4 bearish ones
    (plunge, plunges, downgrade, lawsuit): (5 - 4) / 9.
    """
    scores, _ = news_signal.signals(
        [
            "Apple beats estimates and wins a partnership",
            "Apple plunges after a downgrade and a lawsuit",
        ],
        ["AAPL"],
    )
    assert scores["AAPL"] == round((5 - 4) / 9, 3)


def test_silence_is_absence_not_zero() -> None:
    scores, flags = news_signal.signals(["Fed raises rates again"], ["AAPL"])
    assert "AAPL" not in scores
    assert not flags


def test_short_tickers_match_whole_words_only() -> None:
    scores, _ = news_signal.signals(["Visa expands cardholder benefits"], ["V"])
    assert scores["V"] > 0
    scores, _ = news_signal.signals(["Avocado prices surge"], ["V"])
    assert "V" not in scores  # "avocado" contains a v, but not the word "V"


def test_ticker_aliases_match_company_names() -> None:
    scores, _ = news_signal.signals(["Coca-Cola tops estimates and raises guidance"], ["KO"])
    assert scores["KO"] > 0


def test_event_flags() -> None:
    _, flags = news_signal.signals(["Apple hit with a class action lawsuit"], ["AAPL"])
    assert flags["AAPL"] == "legal"


def test_tagged_headlines_score_without_alias_text() -> None:
    """Alpaca-tagged rows count for the symbol even if the title is opaque."""
    scores, _ = news_signal.signals(
        ["Fed raises rates"], ["SPY"], tagged={"SPY": ["Index hits a record high"]}
    )
    assert scores["SPY"] > 0


def test_tagged_and_pooled_headlines_are_combined() -> None:
    scores, _ = news_signal.signals(
        ["Apple beats estimates"], ["AAPL"], tagged={"AAPL": ["iPhone demand soars"]}
    )
    assert scores["AAPL"] > 0


def test_tagged_and_pooled_headlines_are_not_duplicated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same story in both sources is one hit, not two."""
    seen: list[list[str]] = []

    def _scorer(texts: list[str]) -> list[float]:
        seen.append(list(texts))
        return [0.5 for _ in texts]

    monkeypatch.setattr(news_signal, "_get_model_scorer", lambda: _scorer)
    news_signal.signals(["Apple beats estimates"], ["AAPL"], tagged={"AAPL": ["Apple beats estimates"]})

    assert seen == [["Apple beats estimates"]]


def test_model_backend_averages_per_headline_polarity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        news_signal,
        "_get_model_scorer",
        lambda: lambda texts: [0.5 if "beat" in t else -0.4 for t in texts],
    )
    scores, _ = news_signal.signals(
        ["Apple beats estimates", "Apple plunges after a downgrade"], ["AAPL"]
    )
    assert scores["AAPL"] == round((0.5 - 0.4) / 2, 3)


def test_model_backend_applies_to_tagged_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        news_signal, "_get_model_scorer", lambda: lambda texts: [0.8 for _ in texts]
    )
    scores, _ = news_signal.signals([], ["SPY"], tagged={"SPY": ["anything about the index"]})
    assert scores["SPY"] == 0.8


def test_model_failure_falls_back_to_keywords(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(texts: list[str]) -> list[float]:
        raise RuntimeError("model gone")

    monkeypatch.setattr(news_signal, "_get_model_scorer", lambda: _boom)
    scores, _ = news_signal.signals(["Apple beats estimates"], ["AAPL"])
    assert scores["AAPL"] > 0  # keyword path still works


def test_empty_evidence_is_silence() -> None:
    scores, flags = news_signal.signals([], ["AAPL"])
    assert scores == {} and flags == {}


def test_etf_aliases_reach_funds_whose_ticker_never_appears() -> None:
    scores, _ = news_signal.signals(["Gold prices hit a record high"], ["GLD"])
    assert scores["GLD"] > 0


def test_alias_word_boundaries_block_prefix_false_hits() -> None:
    scores, _ = news_signal.signals(["Goldman Sachs reports earnings"], ["GLD"])
    assert "GLD" not in scores  # "gold" inside "Goldman" is not the metal


def test_crypto_aliases() -> None:
    scores, _ = news_signal.signals(["Ethereum ETF inflows accelerate"], ["ETH/USD"])
    assert scores["ETH/USD"] > 0
