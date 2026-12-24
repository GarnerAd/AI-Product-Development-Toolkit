"""Unit tests for LLM health reporting (offline: httpx is stubbed)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.services.llm.deepseek as deepseek
from app.services.llm.deepseek import llm_status, sentiment_summary


def test_status_reports_unconfigured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key="  "))
    monkeypatch.setattr(deepseek, "_last_call", None)

    status = llm_status()

    assert status["configured"] is False
    assert status["healthy"] is False
    assert status["using_fallback"] is True
    assert status["last_call"] is None


def test_missing_key_records_heuristic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key=""))
    monkeypatch.setattr(deepseek, "_last_call", None)

    result = sentiment_summary(["stocks rally on strong earnings"])

    status = llm_status()
    assert result["tone"] == "risk-on"  # heuristic path
    assert status["using_fallback"] is True
    assert status["last_call"]["status"] == "no-key"
    assert status["last_call"]["fell_back"] is True


def test_api_failure_is_recorded_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unfunded account must show up in health instead of degrading silently."""
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key="sk-test"))
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 402
        text = '{"error":{"type":"insufficient_balance_error","message":"Insufficient Balance"}}'

        def json(self):
            return {
                "error": {"type": "insufficient_balance_error", "message": "Insufficient Balance"}
            }

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    result = sentiment_summary(["stocks fall on weak demand"])

    status = llm_status()
    assert "bearish keyword signals" in result["summary"]  # keyword fallback
    assert status["healthy"] is False
    assert status["last_call"]["status"] == 402
    assert "insufficient_balance_error" in status["last_call"]["error"]


def test_successful_call_marks_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key="sk-test"))
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "Risk-on: earnings are strong."}}]}

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    result = sentiment_summary(["stocks rally"])

    status = llm_status()
    # The label is returned separately and stripped from the prose, so the UI
    # renders "risk-on · earnings are strong." rather than repeating it.
    assert result["tone"] == "risk-on"
    assert result["summary"] == "earnings are strong."
    assert status["healthy"] is True
    assert status["using_fallback"] is False
    assert status["last_call"]["ok"] is True


def test_portfolio_brief_falls_back_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key=""))
    monkeypatch.setattr(deepseek, "_last_call", None)

    out = deepseek.portfolio_brief(
        {
            "nav": 880.0,
            "cash": 280.0,
            "today_pct": 0.14,
            "unrealized_pct": 0.36,
            "ytd_pct": 3.0,
            "benchmark_pct": 6.67,
            "positions": [
                {"symbol": "AMD", "weight_pct": 7.3, "unrealized": 6.9, "stop_away_pct": -10.5}
            ],
            "nearest_stop": {"symbol": "AMD", "away_pct": -10.5},
        }
    )

    assert out["source"] == "fallback"
    assert "880.00" in out["text"]
    assert "closest stop AMD" in out["text"]
    assert llm_status()["last_call"]["status"] == "no-key"


def test_portfolio_brief_uses_llm_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key="sk-test"))
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "Book is 76% invested; AMD is nearest its stop."}}]}

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    out = deepseek.portfolio_brief({"nav": 880.0, "positions": []})

    assert out == {"text": "Book is 76% invested; AMD is nearest its stop.", "source": "llm"}
    assert llm_status()["healthy"] is True


def test_market_brief_falls_back_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key=""))
    monkeypatch.setattr(deepseek, "_last_call", None)

    out = deepseek.market_brief(
        {"symbol": "KO", "risk_on": 0.62, "value": 0.5, "regime": "risk-on · trending"}
    )

    assert out["source"] == "fallback"
    assert "risk-on" in out["text"]
    assert llm_status()["last_call"]["status"] == "no-key"


def test_market_brief_uses_llm_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek, "get_settings", lambda: SimpleNamespace(deepseek_api_key="sk-test"))
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "KO momentum is firm but stretched."}}]}

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    out = deepseek.market_brief({"symbol": "KO", "risk_on": 0.6, "value": 0.5})

    assert out == {"text": "KO momentum is firm but stretched.", "source": "llm"}
    assert llm_status()["healthy"] is True


def test_market_brief_falls_back_on_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(deepseek_api_key="sk-test", llm_api_key="", llm_base_url="", llm_model=""),
    )
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 402
        text = '{"error":{"type":"insufficient_balance_error","message":"Insufficient Balance"}}'

        def json(self):
            return {"error": {"type": "insufficient_balance_error", "message": "Insufficient Balance"}}

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    out = deepseek.market_brief({"symbol": "KO", "risk_on": 0.4, "value": -0.2})

    assert out["source"] == "fallback"
    assert "risk-off" in out["text"]
    assert llm_status()["last_call"]["status"] == 402


def test_deepseek_key_is_used_when_llm_key_is_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing installs have only DEEPSEEK_API_KEY set; they must keep working."""
    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(deepseek_api_key="sk-deepseek", llm_api_key="  ", llm_base_url="", llm_model=""),
    )

    llm = deepseek._resolve()

    assert llm.key == "sk-deepseek"
    assert llm.url == "https://api.deepseek.com/chat/completions"
    assert llm.model == "deepseek-chat"


def test_custom_openai_compatible_endpoint_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM_BASE_URL/LLM_MODEL/LLM_API_KEY must reach the wire, not just config."""
    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(
            deepseek_api_key="sk-deepseek",
            llm_api_key="sk-other",
            llm_base_url="https://api.openai.com/v1/",
            llm_model="gpt-4o-mini",
        ),
    )
    monkeypatch.setattr(deepseek, "_last_call", None)
    seen: dict = {}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "Risk-on: earnings are firm."}}]}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["model"] = kwargs["json"]["model"]
        seen["auth"] = kwargs["headers"]["Authorization"]
        return _Resp()

    monkeypatch.setattr(deepseek.httpx, "post", fake_post)

    sentiment_summary(["stocks rally"])
    status = llm_status()

    # Trailing slash stripped, /chat/completions appended: the caller sets the
    # base (including any version path), never the full resource URL.
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["model"] == "gpt-4o-mini"
    assert seen["auth"] == "Bearer sk-other"
    assert status["configured"] is True
    assert status["model"] == "gpt-4o-mini"
    assert status["endpoint"] == "api.openai.com"


def test_loopback_endpoint_needs_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A local Ollama must work with no key and get a cold-start timeout."""
    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(
            deepseek_api_key="",
            llm_api_key="",
            llm_base_url="http://127.0.0.1:11434/v1",
            llm_model="qwen2.5:3b",
            llm_timeout=15.0,
        ),
    )
    monkeypatch.setattr(deepseek, "_last_call", None)
    seen: dict = {}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "risk-on; Earnings are firm."}}]}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["headers"] = kwargs["headers"]
        seen["timeout"] = kwargs["timeout"]
        return _Resp()

    monkeypatch.setattr(deepseek.httpx, "post", fake_post)

    result = sentiment_summary(["stocks rally"])

    assert seen["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    # No key to leak, so no Authorization header at all.
    assert seen["headers"] == {}
    # Raised to the local floor: 15s cannot survive a 30s cold model load.
    assert seen["timeout"] >= deepseek.LOCAL_TIMEOUT
    assert result["tone"] == "risk-on"
    assert llm_status()["configured"] is True


def test_custom_host_without_its_own_key_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never ship the DeepSeek key to a host the user did not name it for."""
    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(
            deepseek_api_key="sk-deepseek",
            llm_api_key="",
            llm_base_url="https://api.groq.com/openai/v1",
            llm_model="llama-3.1-8b-instant",
            llm_timeout=15.0,
        ),
    )
    monkeypatch.setattr(deepseek, "_last_call", None)

    called = {"n": 0}
    monkeypatch.setattr(
        deepseek.httpx, "post", lambda *a, **k: called.__setitem__("n", called["n"] + 1)
    )

    result = sentiment_summary(["stocks rally"])

    assert called["n"] == 0  # no request, so no key on the wire
    assert "keyword signals" in result["summary"]  # heuristic
    assert llm_status()["configured"] is False
    assert llm_status()["last_call"]["status"] == "no-key"


def test_label_is_read_from_the_start_not_substring(monkeypatch: pytest.MonkeyPatch) -> None:
    """`neutral with a tilt towards risk-on` is a neutral call, not risk-on."""
    assert deepseek._parse_label("neutral with a slight tilt towards risk-on.") == "neutral"
    assert deepseek._parse_label("risk-on; Markets rallied hard.") == "risk-on"
    assert deepseek._parse_label("RISK-OFF\nDemand is collapsing.") == "risk-off"
    # Model ignores the format entirely: still better than defaulting blindly.
    assert deepseek._parse_label("Markets look risk-off to me.") == "risk-off"
    assert deepseek._parse_label("No idea.") == "neutral"


def test_label_is_stripped_from_the_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    """The UI prints `tone` separately, so the summary must not repeat it."""
    assert deepseek._strip_label("risk-on; Markets rallied hard.", "risk-on") == "Markets rallied hard."
    assert (
        deepseek._strip_label("risk-off\nDemand is collapsing.", "risk-off") == "Demand is collapsing."
    )
    # A bare label leaves nothing to show, so keep the original rather than "".
    assert deepseek._strip_label("risk-on", "risk-on") == "risk-on"

    monkeypatch.setattr(
        deepseek,
        "get_settings",
        lambda: SimpleNamespace(
            deepseek_api_key="",
            llm_api_key="",
            llm_base_url="http://127.0.0.1:11434/v1",
            llm_model="qwen2.5:3b",
            llm_timeout=15.0,
        ),
    )
    monkeypatch.setattr(deepseek, "_last_call", None)

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {"message": {"content": "neutral; Flows are mixed and volumes are thin."}}
                ]
            }

    monkeypatch.setattr(deepseek.httpx, "post", lambda *a, **k: _Resp())

    result = sentiment_summary(["stocks drift"])

    assert result["tone"] == "neutral"
    assert result["summary"] == "Flows are mixed and volumes are thin."
