"""LLM client — used ONLY for reasoning, summaries, and idea generation.

Speaks the OpenAI `/chat/completions` shape, so any compatible endpoint works
(DeepSeek by default; set `LLM_BASE_URL`/`LLM_MODEL`/`LLM_API_KEY` for OpenAI,
Together, Groq, a local Ollama or vLLM server, ...).

Position sizing, risk checks, and order placement are deterministic Python and
never pass through the LLM. Without a key, or when the provider returns an
error, the summary falls back to a deterministic keyword-based heuristic so the
pipeline runs offline.
"""
from __future__ import annotations

import threading
import time
from typing import NamedTuple
from urllib.parse import urlparse

import httpx

from ...config import get_settings

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = 15.0

# A local server needs no key, and needs longer than a hosted API: loading a
# 4.7 GB model into RAM took ~30s on an 8 GB machine, so a 15s timeout would
# report a cold start as a failure and fall back to the heuristic.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
LOCAL_TIMEOUT = 120.0

TONES = ("risk-on", "risk-off", "neutral")

BULLISH = ("rise", "rally", "gain", "beat", "strong", "upgrade", "surge", "growth", "record", "outperform", "bull")
BEARISH = ("fall", "drop", "slide", "miss", "weak", "downgrade", "recession", "loss", "cut", "sell", "fear", "plunge")


class LLM(NamedTuple):
    """Resolved endpoint settings for one call."""

    key: str
    base_url: str
    model: str
    timeout: float = DEFAULT_TIMEOUT

    @property
    def url(self) -> str:
        return f"{self.base_url}/chat/completions"

    @property
    def host(self) -> str:
        """`api.deepseek.com` — safe to report in health without leaking the key."""
        return urlparse(self.base_url).netloc or self.base_url

    @property
    def is_local(self) -> bool:
        return (urlparse(self.base_url).hostname or "").lower() in LOOPBACK_HOSTS

    @property
    def configured(self) -> bool:
        """Usable if a key is set, or if it is a local server that ignores keys."""
        return bool(self.key) or self.is_local


def _resolve() -> LLM:
    """Read the endpoint from settings, falling back to the DeepSeek defaults.

    The `DEEPSEEK_API_KEY` fallback applies *only* while the base URL is still
    DeepSeek's. Pointing `LLM_BASE_URL` at another host without setting
    `LLM_API_KEY` therefore fails closed to the heuristic instead of shipping a
    DeepSeek key to a third party.
    """
    settings = get_settings()
    base = (getattr(settings, "llm_base_url", "") or "").strip().rstrip("/") or DEFAULT_BASE_URL
    model = (getattr(settings, "llm_model", "") or "").strip() or DEFAULT_MODEL
    # Strip *before* falling back: a blank-but-present `LLM_API_KEY=` in .env is
    # truthy as a raw string and would otherwise shadow the fallback.
    key = (getattr(settings, "llm_api_key", "") or "").strip()
    if not key and base == DEFAULT_BASE_URL:
        key = settings.deepseek_api_key.strip()
    timeout = float(getattr(settings, "llm_timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)

    llm = LLM(key=key, base_url=base, model=model, timeout=timeout)
    # Raise — never lower — the budget for a local server: a 5s timeout on a
    # cold Ollama process turns every first call of the day into a fallback.
    return llm._replace(timeout=max(timeout, LOCAL_TIMEOUT)) if llm.is_local else llm


# Outcome of the most recent sentiment call. Every API failure is swallowed and
# replaced by the heuristic, so this record is the only way a revoked key or an
# unfunded account becomes visible without reading the logs.
_last_call: dict | None = None
_lock = threading.Lock()


def _record(*, ok: bool, status: int | str, error: str | None, fell_back: bool) -> None:
    global _last_call
    with _lock:
        _last_call = {
            "ts": time.time(),
            "ok": ok,
            "status": status,
            "error": error,
            "fell_back": fell_back,
        }


def llm_status() -> dict:
    """Report LLM configuration and the last call outcome (never calls the API)."""
    llm = _resolve()
    with _lock:
        last = dict(_last_call) if _last_call else None
    return {
        "configured": llm.configured,
        "model": llm.model,
        "endpoint": llm.host,
        "timeout": llm.timeout,
        "healthy": bool(last and last["ok"]),
        "using_fallback": bool(last is None or not last["ok"]),
        "last_call": last,
    }


def sentiment_summary(headlines: list[str]) -> dict:
    """Return {tone, summary} for a batch of headlines."""
    llm = _resolve()
    if not llm.configured:
        _record(ok=False, status="no-key", error="no LLM key is configured", fell_back=True)
        return _heuristic(headlines)

    result, meta = _llm_summary(headlines, llm)
    _record(**meta)
    return result


def _heuristic(headlines: list[str]) -> dict:
    lowered = " ".join(h.lower() for h in headlines)
    positive = sum(lowered.count(w) for w in BULLISH)
    negative = sum(lowered.count(w) for w in BEARISH)
    if positive > negative:
        tone = "risk-on"
    elif negative > positive:
        tone = "risk-off"
    else:
        tone = "neutral"
    return {
        "tone": tone,
        "summary": f"{positive} bullish vs {negative} bearish keyword signals across {len(headlines)} headlines",
    }


def _completion(system: str, user: str, llm: LLM, *, max_tokens: int = 80) -> tuple[str | None, dict]:
    """POST a chat completion; return (text|None, meta) where meta feeds health."""
    try:
        resp = httpx.post(
            llm.url,
            headers={"Authorization": f"Bearer {llm.key}"} if llm.key else {},
            json={
                "model": llm.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_tokens": max_tokens,
            },
            timeout=llm.timeout,
        )
    except Exception as exc:  # noqa: BLE001 — transport failures must not break callers
        return None, {
            "ok": False,
            "status": "transport-error",
            "error": f"{type(exc).__name__}: {exc}",
            "fell_back": True,
        }

    if resp.status_code != 200:
        return None, {
            "ok": False,
            "status": resp.status_code,
            "error": _error_detail(resp),
            "fell_back": True,
        }

    try:
        text = resp.json()["choices"][0]["message"]["content"].strip()
    except (ValueError, KeyError, IndexError):
        return None, {
            "ok": False,
            "status": resp.status_code,
            "error": "unexpected response shape",
            "fell_back": True,
        }

    return text, {"ok": True, "status": resp.status_code, "error": None, "fell_back": False}


SENTIMENT_SYSTEM = (
    "Label market sentiment from the headlines. Reply with exactly two lines.\n"
    "Line 1: one word — risk-on, risk-off, or neutral.\n"
    "Line 2: one sentence, at most 30 words, of reasoning. No preamble, no markdown."
)


def _parse_label(text: str) -> str:
    """Read the tone from the *start* of the reply.

    Anchoring matters: a model writing "neutral with a slight tilt towards
    risk-on" is calling it neutral, but a substring scan reports risk-on and the
    label leaks into the watchlist UI. Models do not always honour "two lines"
    either — qwen2.5 answers `risk-on; Markets rallied...` — hence the separator
    tolerance in `_strip_label`.
    """
    head = text.strip().lower()
    for tone in TONES:
        if head.startswith(tone):
            return tone
    # Ignored the format; a substring hit is still better than guessing.
    for tone in TONES:
        if tone in head:
            return tone
    return "neutral"


def _strip_label(text: str, tone: str) -> str:
    """Drop the leading label so the UI never shows "risk-on · risk-on; ..."."""
    body = text.strip()
    if body.lower().startswith(tone):
        body = body[len(tone):].lstrip(" \t\n;:,-–—.")
    return body.strip() or text.strip()


def _llm_summary(headlines: list[str], llm: LLM) -> tuple[dict, dict]:
    """Return (summary, meta); meta records the outcome for `llm_status()`."""
    text, meta = _completion(
        SENTIMENT_SYSTEM, "\n".join(f"- {h}" for h in headlines[:20]), llm, max_tokens=80
    )
    if text is None:
        return _heuristic(headlines), meta

    tone = _parse_label(text)
    return {"tone": tone, "summary": _strip_label(text, tone)}, meta


def _error_detail(resp: httpx.Response) -> str:
    """Extract a short, human-readable reason from an API failure response."""
    try:
        error = resp.json().get("error", {})
        message = str(error.get("message", ""))[:200]
        return f"{error.get('type', '?')}: {message}"
    except ValueError:
        return resp.text[:200]


BRIEF_SYSTEM = (
    "You are a markets desk analyst. Reply with one short sentence, at most 25 "
    "words, describing the trading signal. No preamble, no markdown."
)


def _brief_fallback(context: dict) -> str:
    """Deterministic one-liner used when the LLM is unavailable."""
    risk_on = float(context.get("risk_on", 0.5))
    value = float(context.get("value", 0.0))
    tone = "risk-on" if risk_on >= 0.5 else "risk-off"
    regime = str(context.get("regime") or "").strip()
    return f"{tone} (pulse {risk_on:.0%}); signal {value:+.3f}; {regime}".strip()


def market_brief(context: dict) -> dict:
    """One-line narrative for a workflow signal.

    Returns ``{"text", "source"}`` where source is ``"llm"`` or ``"fallback"``.
    Failures are recorded via `_record` so `llm_status()` reports them.
    """
    fallback = _brief_fallback(context)
    llm = _resolve()
    if not llm.configured:
        _record(ok=False, status="no-key", error="no LLM key is configured", fell_back=True)
        return {"text": fallback, "source": "fallback"}

    user = (
        f"Symbol: {context.get('symbol') or 'n/a'}\n"
        f"Regime: {context.get('regime') or 'unknown'}\n"
        f"Risk-on score: {float(context.get('risk_on', 0.5)):.0%}\n"
        f"Signal value: {float(context.get('value', 0.0)):+.3f}"
    )
    text, meta = _completion(BRIEF_SYSTEM, user, llm, max_tokens=90)
    _record(**meta)
    if not text:
        return {"text": fallback, "source": "fallback"}
    return {"text": text, "source": "llm"}


PORTFOLIO_SYSTEM = (
    "You are a portfolio risk analyst. Reply with at most two short sentences "
    "(max 45 words) on this book: exposure, P&L, and the position nearest its "
    "stop or target. No preamble, no markdown."
)


def _portfolio_fallback(context: dict) -> str:
    """Deterministic book summary used when the LLM is unavailable."""
    parts: list[str] = []
    nav = context.get("nav")
    if isinstance(nav, (int, float)):
        parts.append(f"NAV ${nav:,.2f}")
    count = len(context.get("positions") or [])
    parts.append(f"{count} position{'s' if count != 1 else ''}")
    day = context.get("today_pct")
    if isinstance(day, (int, float)):
        parts.append(f"today {day:+.2f}%")
    ytd, bench = context.get("ytd_pct"), context.get("benchmark_pct")
    if isinstance(ytd, (int, float)) and isinstance(bench, (int, float)):
        parts.append(f"YTD {ytd:+.2f}% vs SPY {bench:+.2f}%")
    nearest = context.get("nearest_stop")
    if isinstance(nearest, dict):
        parts.append(f"closest stop {nearest['symbol']} {nearest['away_pct']:+.1f}%")
    return "; ".join(parts) + "."


def portfolio_brief(context: dict) -> dict:
    """Two-sentence read of a portfolio; ``{"text", "source"}`` like `market_brief`."""
    fallback = _portfolio_fallback(context)
    llm = _resolve()
    if not llm.configured:
        _record(ok=False, status="no-key", error="no LLM key is configured", fell_back=True)
        return {"text": fallback, "source": "fallback"}

    rows = []
    for p in (context.get("positions") or [])[:10]:
        stop = p.get("stop_away_pct")
        rows.append(
            f"{p.get('symbol')} weight {p.get('weight_pct')}% (uPL {float(p.get('unrealized', 0.0)):+.2f}"
            + (f", stop {stop:+.1f}%" if isinstance(stop, (int, float)) else "")
            + (f", target {p['target_away_pct']:+.1f}%" if isinstance(p.get("target_away_pct"), (int, float)) else "")
            + ")"
        )
    user = "\n".join(
        [
            f"NAV ${context.get('nav')} · cash ${context.get('cash')}",
            f"Today {context.get('today_pct')}% · unrealised {context.get('unrealized_pct')}%"
            f" · YTD {context.get('ytd_pct')}% vs SPY {context.get('benchmark_pct')}%",
            "Positions: " + "; ".join(rows),
        ]
    )
    text, meta = _completion(PORTFOLIO_SYSTEM, user, llm, max_tokens=90)
    _record(**meta)
    if not text:
        return {"text": fallback, "source": "fallback"}
    return {"text": text, "source": "llm"}