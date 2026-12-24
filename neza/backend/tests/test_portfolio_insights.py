"""PORT screen AI insights: book context assembly + LLM/fallback wiring."""
from __future__ import annotations

import pytest

from app.services.portfolio import insights
from app.services.portfolio import manager as manager_module


def _overview() -> dict:
    return {
        "key": "@broker",
        "empty": False,
        "kpis": {
            "nav": {"value": 880.0, "holdings": 600.0, "cash": 280.0},
            "today": {"abs": 1.2, "pct": 0.14},
            "unrealized": {"abs": 3.2, "pct": 0.0036},
            "ytd_return": {"value": 0.03, "benchmark": 0.0667},
        },
        "positions": [
            {"symbol": "AMD", "weight": 0.073, "last_price": 512.0, "unrealized": 6.9},
            {"symbol": "DOGEUSD", "weight": 0.24, "last_price": 0.05, "unrealized": -4.0},
        ],
    }


def test_insights_build_percent_context_and_use_the_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "overview", lambda key=None: _overview())
    monkeypatch.setattr(
        insights,
        "_plans_by_symbol",
        lambda: {
            "AMD": {"symbol": "AMD", "stop": 458.0, "target": 600.0},
            "DOGEUSD": {"symbol": "DOGE/USD", "stop": 0.0448, "target": 0.0629},
        },
    )
    seen: dict = {}

    def fake_brief(context: dict) -> dict:
        seen.update(context)
        return {"text": "stub read", "source": "llm"}

    monkeypatch.setattr(insights, "portfolio_brief", fake_brief)

    out = insights.portfolio_insights("@broker")

    assert out["text"] == "stub read"
    assert out["source"] == "llm"
    assert seen["today_pct"] == pytest.approx(0.14)      # already a percent
    assert seen["unrealized_pct"] == pytest.approx(0.36)  # fraction -> percent
    assert seen["ytd_pct"] == pytest.approx(3.0)
    assert seen["benchmark_pct"] == pytest.approx(6.67)
    amd = next(p for p in seen["positions"] if p["symbol"] == "AMD")
    assert amd["weight_pct"] == pytest.approx(7.3)
    assert amd["stop_away_pct"] == pytest.approx(-10.5, abs=0.1)  # 458/512 - 1
    doge = next(p for p in seen["positions"] if p["symbol"] == "DOGEUSD")
    assert doge["stop_away_pct"] == pytest.approx(-10.4, abs=0.1)  # 0.0448/0.05 - 1
    assert seen["nearest_stop"]["symbol"] in {"AMD", "DOGEUSD"}


def test_insights_handle_an_empty_book(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        manager_module, "overview", lambda key=None: {"empty": True, "note": "No positions yet."}
    )

    out = insights.portfolio_insights("@broker")

    assert out["source"] == "empty"
    assert "No positions" in out["text"]
