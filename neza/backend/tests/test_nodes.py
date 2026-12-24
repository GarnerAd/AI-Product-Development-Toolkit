"""Unit tests for the workflow node engine."""
from __future__ import annotations

import pandas as pd
import pytest

from app.services.nodes.expr import safe_eval
from app.services.nodes.executor import execute_graph


@pytest.fixture(autouse=True)
def _uptrend_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic rising price path for the market_data node.

    These tests assert that a momentum signal fires (expression `value > 0`).
    Reading a seeded synthetic series made that depend on which way the random
    walk happened to drift, so it flipped whenever the history length changed.
    """
    from app.services import universe

    index = pd.bdate_range("2023-01-02", periods=300)
    series = pd.Series([100.0 * 1.001**i for i in range(300)], index=index)
    monkeypatch.setattr(universe, "close_series", lambda key, *a, **k: series)


def _graph() -> dict:
    return {
        "symbol": "KO",
        "nodes": [
            {"id": "n1", "type": "market_data", "params": {"symbol": "KO"}, "position": {}},
            {"id": "n2", "type": "indicator", "params": {"kind": "momentum", "window": 63}, "position": {}},
            {"id": "n3", "type": "python_code", "params": {"expression": "value > 0"}, "position": {}},
            {"id": "n4", "type": "stage_order", "params": {"size_pct": 0.05}, "position": {}},
        ],
        "edges": [
            {"source": "n1", "target": "n2"},
            {"source": "n2", "target": "n3"},
            {"source": "n3", "target": "n4"},
        ],
    }


def test_safe_eval() -> None:
    assert safe_eval("value > 0", {"value": 0.5}) == 1.0
    assert safe_eval("value > 0", {"value": -0.5}) == 0.0
    assert safe_eval("abs(value * 2)", {"value": -3.0}) == 6.0
    assert safe_eval("value", {"value": 7.0}) == 7.0


def test_execute_linear_graph_produces_ticket() -> None:
    result = execute_graph(_graph())
    assert result["error"] is None
    assert len(result["results"]) == 4
    assert all(r["status"] == "ok" for r in result["results"])
    assert all(r["latency_ms"] > 0 for r in result["results"])
    assert result["ticket"] is not None
    assert result["ticket"]["side"] in {"buy", "sell"}


def test_execute_detects_cycle() -> None:
    graph = _graph()
    graph["edges"].append({"source": "n4", "target": "n1"})
    result = execute_graph(graph)
    assert result["error"] == "cycle"


def test_ai_brief_node_reports_its_source(monkeypatch) -> None:
    """The brief node routes through the LLM helper instead of formatting a string."""
    import app.services.llm.deepseek as deepseek

    monkeypatch.setattr(
        deepseek, "market_brief", lambda ctx: {"text": "stub brief", "source": "llm"}
    )

    graph = {
        "symbol": "KO",
        "nodes": [{"id": "n1", "type": "ai_brief", "params": {}, "position": {}}],
        "edges": [],
    }
    result = execute_graph(graph)

    assert result["results"][0]["output"] == {"summary": "stub brief", "source": "llm"}