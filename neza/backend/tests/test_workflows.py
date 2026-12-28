"""Tests for persisted node workflows, scheduling, and risk routing."""
from __future__ import annotations

import pytest

from app.db import init_db
from app.services.nodes import store
from app.services.nodes.executor import execute_active_workflow, execute_graph
from app.services.nodes.trading import route_ticket

GRAPH = {
    "symbol": "KO",
    "nodes": [
        {"id": "n1", "type": "market_data", "params": {"symbol": "KO"}, "position": {}},
        {"id": "n2", "type": "indicator", "params": {"kind": "momentum", "window": 63}, "position": {}},
        {"id": "n3", "type": "python_code", "params": {"expression": "value > 0"}, "position": {}},
        {"id": "n4", "type": "stage_order", "params": {"size_pct": 0.02}, "position": {}},
    ],
    "edges": [
        {"source": "n1", "target": "n2"},
        {"source": "n2", "target": "n3"},
        {"source": "n3", "target": "n4"},
    ],
}

TICKET = {"symbol": "KO", "side": "buy", "quantity": 10, "price": 60.0}


def _portfolio():
    from app.schemas.agent import PortfolioSnapshot

    return PortfolioSnapshot(nav=1_000_000.0, positions=[], daily_pnl=0.0, drawdown=0.0, trades_today=0)


def _market(open_: bool = True, price: float = 60.0):
    from app.schemas.agent import MarketSnapshot

    return MarketSnapshot(
        market_open=open_, quotes={"KO": {"price": price, "avg_volume": 10_000_000}}
    )


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


@pytest.fixture(autouse=True)
def _uptrend_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic rising prices so the graph's momentum condition fires."""
    import pandas as pd

    from app.services import universe

    index = pd.bdate_range("2023-01-02", periods=300)
    series = pd.Series([100.0 * 1.001**i for i in range(300)], index=index)
    monkeypatch.setattr(universe, "close_series", lambda key, *a, **k: series)

def test_save_list_and_single_deployment() -> None:
    saved = store.save_workflow("alpha", GRAPH)
    assert saved["name"] == "alpha"
    assert saved["deployed"] is False

    store.save_workflow("beta", GRAPH)
    assert {w["name"] for w in store.list_workflows()} == {"alpha", "beta"}

    store.deploy_workflow("alpha")
    assert store.active_workflow()["name"] == "alpha"

    # Deploying another workflow must retire the previous one.
    store.deploy_workflow("beta")
    assert store.active_workflow()["name"] == "beta"
    assert store.get_workflow("alpha")["deployed"] is False


def test_execute_emits_real_node_events() -> None:
    """The SSE route forwards these; they must bracket every node."""
    events: list[dict] = []

    execute_graph(GRAPH, on_event=events.append)

    kinds = [e["type"] for e in events]
    assert kinds[0] == "run_started"
    assert kinds[-1] == "run_finished"
    started = [e for e in events if e["type"] == "node_started"]
    finished = [e for e in events if e["type"] == "node_finished"]
    assert len(started) == len(GRAPH["nodes"]) == len(finished)
    assert all(e["label"] for e in started)
    assert all(e["latency_ms"] >= 0 for e in finished)
    # Every start is followed by its own finish, in execution order.
    assert [e["id"] for e in started] == [e["id"] for e in finished]


def test_run_ids_increment_per_execution() -> None:
    first = execute_graph(GRAPH)["run_id"]
    second = execute_graph(GRAPH)["run_id"]

    assert second == first + 1


def test_library_entries_carry_a_category_and_icon() -> None:
    from app.services.nodes.nodes import NODE_LIBRARY

    for node_type, spec in NODE_LIBRARY.items():
        assert spec["category"], node_type
        assert spec["icon"], node_type
        assert spec["modeled_ms"] >= 0, node_type


def test_graph_survives_a_round_trip() -> None:
    store.save_workflow("alpha", GRAPH)

    loaded = store.get_workflow("alpha")

    assert loaded["graph"]["symbol"] == "KO"
    assert len(loaded["graph"]["nodes"]) == 4


def test_manual_execute_still_never_trades() -> None:
    """The click path stages a ticket only; trading happens on the scheduled path."""
    result = execute_graph(GRAPH)

    assert result["ticket"] is not None
    assert "trade" not in result


def test_no_deployed_workflow_is_idle() -> None:
    assert execute_active_workflow()["status"] == "idle"


def test_ticket_is_rejected_outside_market_hours() -> None:
    result = route_ticket(TICKET, market_open=False, market=_market(open_=False))

    assert result["approved"] is False
    assert "outside market hours" in result["reason"]
    assert result["fill"] is None


def test_ticket_is_blocked_by_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.control.is_kill_switch_active", lambda: True)

    result = route_ticket(TICKET, market_open=True)

    assert result["approved"] is False
    assert "kill switch" in result["reason"]


def test_approved_ticket_fills_on_the_paper_broker() -> None:
    result = route_ticket(TICKET, market_open=True, portfolio=_portfolio(), market=_market())

    assert result["approved"] is True
    assert result["risk"]["stop_loss"] == pytest.approx(57.0)
    assert result["fill"]["status"] in {"filled", "accepted"}
    assert result["fill"]["quantity"] == 10


def test_ticket_larger_than_buying_power_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo book approved a $48k order on a $653 balance; the real one must not."""
    from app.schemas.broker import AccountView

    monkeypatch.setattr(
        "app.services.broker_book.snapshot",
        lambda force=False: {
            "account": AccountView(
                equity=889.75, cash=653.49, buying_power=653.49, mode="paper", broker="alpaca"
            ),
            "positions": [],
            "owned": [],
        },
    )

    result = route_ticket(
        {"symbol": "KO", "side": "buy", "quantity": 100, "price": 60.0},
        market_open=True,
        portfolio=_portfolio(),
        market=_market(),
    )

    assert result["approved"] is False
    assert "exceeds buying power" in result["reason"]
    assert result["fill"] is None


def test_deployed_workflow_runs_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.agents.orchestrator.us_market_open", lambda now=None: True)
    monkeypatch.setattr("app.agents.orchestrator.live_portfolio", _portfolio)
    monkeypatch.setattr("app.agents.orchestrator.live_market", lambda market_open=None: _market())
    store.save_workflow("alpha", GRAPH)
    store.deploy_workflow("alpha")

    outcome = execute_active_workflow()

    assert outcome["workflow"] == "alpha"
    assert outcome["status"] in {"filled", "accepted"}
    assert outcome["result"]["ticket"]["symbol"] == "KO"
    assert outcome["trade"]["approved"] is True
    assert outcome["trade"]["fill"]["quantity"] > 0


def test_scheduler_runs_the_workflow_job() -> None:
    from app.scheduler import Scheduler

    scheduler = Scheduler()
    scheduler.start()
    try:
        names = {getattr(job.func, "__name__", "") for job in scheduler._scheduler.get_jobs()}
        assert "job_workflow" in names
    finally:
        scheduler.shutdown()
