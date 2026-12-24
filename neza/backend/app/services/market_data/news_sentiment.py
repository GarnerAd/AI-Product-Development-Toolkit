"""FinBERT headline polarity behind `news_signal.signals()`.

Keyword counting is the deterministic default and the fallback; a model is
only engaged when `NEWS_SENTIMENT_BACKEND` names one, and every loader is lazy
so importing this module never pulls torch or onnxruntime.

Backends:

* "" / "keyword" — no model (the default, and what the tests use);
* "finbert-onnx" — ONNX weights plus a `tokenizers` vocab in
  `NEWS_SENTIMENT_MODEL_DIR` (default: backend/.cache/finbert-onnx), run with
  onnxruntime — no torch, ~20 MB of wheels;
* "finbert-torch" — a transformers pipeline from the same directory, or from
  the hub id `NEWS_SENTIMENT_MODEL_ID` when the directory has no weights.

A load error is remembered so a broken model is not retried on every loop
tick; `get_scorer()` returns None, which `news_signal` reads as "use
keywords". Scores are per-text polarity in [-1, +1] = P(positive) - P(negative).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

from ...config import get_settings

logger = logging.getLogger(__name__)

# backend/.cache/finbert-onnx — kept out of git so the repo never ships weights.
_DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[3] / ".cache" / "finbert-onnx"
_DEFAULT_MODEL_ID = "ProsusAI/finbert"
# Label order of the published FinBERT classifier (ProsusAI/finbert).
_DEFAULT_LABELS = ("positive", "negative", "neutral")

BACKENDS = ("keyword", "finbert-onnx", "finbert-torch")

_scorer: Callable[[list[str]], list[float]] | None = None
_load_failed = False
_lock = threading.Lock()


def get_backend() -> str:
    """The configured sentiment backend, always a member of BACKENDS."""
    value = (getattr(get_settings(), "news_sentiment_backend", "") or "").strip().lower()
    return value if value in BACKENDS else "keyword"


def model_dir() -> Path:
    """Where the local model files live (configurable, gitignored by default)."""
    configured = (getattr(get_settings(), "news_sentiment_model_dir", "") or "").strip()
    return Path(configured).expanduser() if configured else _DEFAULT_MODEL_DIR


def get_scorer() -> Callable[[list[str]], list[float]] | None:
    """Per-text polarity scorer for the configured backend, or None (keywords).

    Loaded once per process; a load failure is remembered so every loop tick
    does not re-attempt a model that cannot work.
    """
    global _scorer, _load_failed
    backend = get_backend()
    if backend == "keyword":
        return None
    if _scorer is not None:
        return _scorer
    with _lock:
        if _scorer is not None:
            return _scorer
        if _load_failed:
            return None
        try:
            _scorer = (
                _load_onnx(model_dir()) if backend == "finbert-onnx" else _load_torch(model_dir())
            )
        except Exception as exc:  # noqa: BLE001 — keyword scoring stays available
            _load_failed = True
            logger.warning("news sentiment model unavailable (%s): %s", backend, exc)
            return None
        return _scorer


def _read_labels(directory: Path) -> tuple[str, ...]:
    """id2label from the model's config.json, else the FinBERT default order."""
    import json

    try:
        cfg = json.loads((directory / "config.json").read_text(encoding="utf-8"))
        mapping = {int(k): str(v).lower() for k, v in (cfg.get("id2label") or {}).items()}
        if mapping and set(mapping.values()) <= {"positive", "negative", "neutral"}:
            return tuple(mapping[k] for k in sorted(mapping))
    except Exception:  # noqa: BLE001 — the default order is right for FinBERT
        pass
    return _DEFAULT_LABELS

def _load_onnx(directory: Path) -> Callable[[list[str]], list[float]]:
    """ONNX FinBERT: a `tokenizers` vocab plus `model.onnx` under `directory`."""
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    session = ort.InferenceSession(
        str(directory / "model.onnx"), providers=["CPUExecutionProvider"]
    )
    labels = _read_labels(directory)
    pos = labels.index("positive")
    neg = labels.index("negative")
    input_names = {i.name for i in session.get_inputs()}

    def score(texts: list[str]) -> list[float]:
        encodings = tokenizer.encode_batch(texts)
        feeds: dict[str, np.ndarray] = {}
        if "input_ids" in input_names:
            feeds["input_ids"] = np.asarray([e.ids for e in encodings], dtype=np.int64)
        if "attention_mask" in input_names:
            feeds["attention_mask"] = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
        if "token_type_ids" in input_names:
            feeds["token_type_ids"] = np.asarray([e.type_ids for e in encodings], dtype=np.int64)
        logits = session.run(None, feeds)[0]
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs = exp / exp.sum(axis=1, keepdims=True)
        return [round(float(probs[i, pos] - probs[i, neg]), 3) for i in range(len(texts))]

    return score


def _load_torch(directory: Path) -> Callable[[list[str]], list[float]]:
    """Transformers pipeline from `directory`, or the hub id when it is empty."""
    from transformers import pipeline

    source = (
        str(directory)
        if (directory / "config.json").exists()
        else (getattr(get_settings(), "news_sentiment_model_id", "") or "").strip()
        or _DEFAULT_MODEL_ID
    )
    pipe = pipeline(
        "text-classification", model=source, top_k=None, truncation=True, max_length=512
    )
    id2label = {str(k): str(v).lower() for k, v in pipe.model.config.id2label.items()}
    pos_key = next(k for k, v in id2label.items() if v == "positive")
    neg_key = next(k for k, v in id2label.items() if v == "negative")

    def score(texts: list[str]) -> list[float]:
        outputs = pipe(texts)
        return [
            round(
                float(
                    sum(o["score"] for o in out if o["label"] == pos_key)
                    - sum(o["score"] for o in out if o["label"] == neg_key)
                ),
                3,
            )
            for out in outputs
        ]

    return score


# Headline -> polarity, so the wire screen and the per-symbol feeds do not
# re-run the model on the same text every poll. Bounded; cleared on overflow.
_text_cache: dict[str, float | None] = {}
_TEXT_CACHE_MAX = 2048


def _keyword_polarity(text: str) -> float | None:
    """Keyword-count polarity for one headline; None when nothing matches."""
    from .news_signal import BEARISH, BULLISH

    lowered = text.lower()
    positive = sum(1 for w in BULLISH if w in lowered)
    negative = sum(1 for w in BEARISH if w in lowered)
    total = positive + negative
    return round((positive - negative) / total, 3) if total else None


def score_headlines(headlines: list[str]) -> list[float | None]:
    """Polarity per headline: the configured model, or keyword counts.

    A headline with no measurable signal scores None (silence, not neutral).
    Scored in one batch, cached per text, and a model failure degrades to the
    keyword path — never raises.
    """
    out: list[float | None] = [None] * len(headlines)
    missing: list[tuple[int, str]] = []
    for i, text in enumerate(headlines):
        if not text:
            continue
        if text in _text_cache:
            out[i] = _text_cache[text]
        else:
            missing.append((i, text))
    if not missing:
        return out

    got: list[float] = []
    scorer = get_scorer()
    if scorer is not None:
        try:
            got = [float(v) for v in scorer([t for _, t in missing])]
        except Exception:  # noqa: BLE001 — the keyword path still works
            got = []
        if len(got) != len(missing):
            got = []

    results: list[float | None] = (
        [round(float(v), 3) for v in got]
        if got
        else [_keyword_polarity(t) for _, t in missing]
    )
    for (i, text), value in zip(missing, results):
        out[i] = value
        if len(_text_cache) >= _TEXT_CACHE_MAX:
            _text_cache.clear()
        _text_cache[text] = value
    return out
