"""Unit tests for the FinBERT backend selection (offline, no model)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.market_data import news_sentiment


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch):
    """Isolate the module-level scorer/backend state between tests."""
    monkeypatch.setattr(news_sentiment, "_scorer", None)
    monkeypatch.setattr(news_sentiment, "_load_failed", False)
    yield


def test_backend_defaults_to_keyword(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        news_sentiment, "get_settings", lambda: SimpleNamespace(news_sentiment_backend="")
    )
    assert news_sentiment.get_backend() == "keyword"


def test_backend_rejects_unknown_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        news_sentiment, "get_settings", lambda: SimpleNamespace(news_sentiment_backend="skynet")
    )
    assert news_sentiment.get_backend() == "keyword"


def test_get_scorer_returns_none_for_keyword(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        news_sentiment, "get_settings", lambda: SimpleNamespace(news_sentiment_backend="")
    )
    assert news_sentiment.get_scorer() is None


def test_get_scorer_remembers_a_load_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(directory):
        raise RuntimeError("no model on disk")

    monkeypatch.setattr(
        news_sentiment,
        "get_settings",
        lambda: SimpleNamespace(news_sentiment_backend="finbert-onnx"),
    )
    monkeypatch.setattr(news_sentiment, "_load_onnx", _boom)

    assert news_sentiment.get_scorer() is None
    assert news_sentiment.get_scorer() is None  # remembered, no re-raise


def test_labels_read_from_config(tmp_path) -> None:
    import json

    (tmp_path / "config.json").write_text(
        json.dumps({"id2label": {"0": "negative", "1": "positive", "2": "neutral"}})
    )
    assert news_sentiment._read_labels(tmp_path) == ("negative", "positive", "neutral")


def test_labels_default_to_finbert_order(tmp_path) -> None:
    assert news_sentiment._read_labels(tmp_path) == ("positive", "negative", "neutral")


def test_score_headlines_keyword_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_sentiment, "_text_cache", {})
    monkeypatch.setattr(news_sentiment, "get_scorer", lambda: None)

    out = news_sentiment.score_headlines(
        ["Apple beats estimates", "Fed holds rates", "Apple plunges after a downgrade"]
    )

    assert out[0] == 1.0
    assert out[1] is None  # no signal is silence, not neutral
    assert out[2] < 0


def test_score_headlines_uses_the_model_in_one_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(news_sentiment, "_text_cache", {})

    def scorer(texts: list[str]) -> list[float]:
        seen.append(list(texts))
        return [0.5, -0.4][: len(texts)]

    monkeypatch.setattr(news_sentiment, "get_scorer", lambda: scorer)

    out = news_sentiment.score_headlines(["Alpha up", "Beta down"])

    assert out == [0.5, -0.4]
    assert seen == [["Alpha up", "Beta down"]], "one batch for the whole wire"


def test_score_headlines_caches_per_text(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    monkeypatch.setattr(news_sentiment, "_text_cache", {})

    def scorer(texts: list[str]) -> list[float]:
        calls["n"] += 1
        return [0.3 for _ in texts]

    monkeypatch.setattr(news_sentiment, "get_scorer", lambda: scorer)

    news_sentiment.score_headlines(["Same story"])
    news_sentiment.score_headlines(["Same story"])

    assert calls["n"] == 1, "a poll of the same wire must not re-run the model"


def test_score_headlines_survives_a_model_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_sentiment, "_text_cache", {})

    def boom(texts: list[str]) -> list[float]:
        raise RuntimeError("model gone")

    monkeypatch.setattr(news_sentiment, "get_scorer", lambda: boom)

    assert news_sentiment.score_headlines(["Apple beats estimates"]) == [1.0]
