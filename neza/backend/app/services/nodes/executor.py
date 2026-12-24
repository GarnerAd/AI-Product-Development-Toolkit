"""Workflow executor: topological execution with per-node latency.

`modeled_ms` is a per-type nominal latency (documented model); the actual
measured compute time is added to it so the UI shows realistic round figures.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from .nodes import NODE_LIBRARY

_state: dict = {"last_execution": None, "deployed": None}


def _nav() -> float:
    """Size against the account that will actually pay, not the demo book."""
    try:
        from ...agents.orchestrator import live_portfolio

        return float(live_portfolio().nav) or 1_000_000.0
    except Exception:  # noqa: BLE001 — offline previews still need a number
        return 1_000_000.0


def execute_graph(request: dict, on_event=None) -> dict:
    """Run the graph in topological order.

    `on_event` receives ``node_started`` / ``node_finished`` dicts as execution
    actually progresses, which is what the NODE screen's SSE stream forwards.
    Callbacks are best-effort: a broken listener must not fail a run that may
    stage an order.
    """
    def emit(event: dict) -> None:
        if on_event is None:
            return
        try:
            on_event(event)
        except Exception:  # noqa: BLE001 — never let the UI break a run
            pass

    node_map = {n["id"]: n for n in request["nodes"]}
    edges = request["edges"]

    # Trade the instrument the graph actually measured. The default workflow
    # fetched KO data but staged a BTC/USD order, because its top-level symbol
    # said BTC/USD while the market_data node said KO.
    symbol = request.get("symbol", "KO")
    for node in request["nodes"]:
        node_symbol = (node.get("params") or {}).get("symbol")
        if node["type"] == "market_data" and node_symbol:
            symbol = node_symbol
            break

    ctx = {"symbol": symbol, "nav": _nav()}

    # Run ids let the screen say "RUN #1430" and let the status bar name the
    # active node. In-memory on purpose: there is no runs table, and inventing
    # one would need a migration. It resets when the backend restarts.
    _state["run_id"] = int(_state.get("run_id", 0)) + 1
    run_id = _state["run_id"]

    # Adjacency + in-degrees.
    indegree = {nid: 0 for nid in node_map}
    children: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge["source"] in node_map and edge["target"] in node_map:
            children[edge["source"]].append(edge["target"])
            indegree[edge["target"]] += 1

    queue = deque([nid for nid in node_map if indegree[nid] == 0])
    order: list[str] = []
    while queue:
        nid = queue.popleft()
        order.append(nid)
        for child in children[nid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)

    if len(order) != len(node_map):
        payload = {"results": [], "ticket": None, "run_id": run_id, "summary": "workflow contains a cycle", "error": "cycle"}
        _state["last_execution"] = payload
        emit({"type": "error", "run_id": run_id, "message": "workflow contains a cycle"})
        return payload

    emit({"type": "run_started", "run_id": run_id, "symbol": symbol, "order": order})

    outputs: dict[str, dict] = {}
    results = []
    ticket = None
    for index, nid in enumerate(order):
        node = node_map[nid]
        spec = NODE_LIBRARY.get(node["type"])
        if spec is None:
            results.append({"id": nid, "type": node["type"], "status": "error", "latency_ms": 0.0, "output": {}})
            emit({"type": "node_finished", "run_id": run_id, "id": nid, "type": node["type"],
                  "status": "error", "latency_ms": 0.0})
            continue

        inputs: dict = {}
        for edge in edges:
            if edge["target"] == nid and edge["source"] in outputs:
                inputs.update(outputs[edge["source"]])

        emit({
            "type": "node_started",
            "run_id": run_id,
            "id": nid,
            "node_type": node["type"],
            "label": spec["label"],
            "modeled_ms": spec["modeled_ms"],
            "index": index,
            "total": len(order),
        })

        start = time.perf_counter()
        try:
            out = spec["execute"](inputs, node.get("params", {}), ctx)
            status = "ok"
        except Exception as exc:  # noqa: BLE001
            out = {"error": str(exc)}
            status = "error"
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        latency = round(elapsed_ms + float(spec["modeled_ms"]), 2)

        outputs[nid] = out
        results.append({"id": nid, "type": node["type"], "status": status, "latency_ms": latency, "output": out})
        emit({
            "type": "node_finished",
            "run_id": run_id,
            "id": nid,
            "node_type": node["type"],
            "label": spec["label"],
            "status": status,
            "latency_ms": latency,
            "summary": _short_output(out),
        })
        if node["type"] == "stage_order" and "ticket" in out:
            ticket = out["ticket"]

    summary = " · ".join(f"{r['type']}={r['status']} {r['latency_ms']}ms" for r in results)
    payload = {"results": results, "ticket": ticket, "run_id": run_id, "summary": summary, "error": None}
    _state["last_execution"] = payload
    emit({"type": "run_finished", "run_id": run_id, "summary": summary, "ticket": ticket})
    return payload


def _short_output(out: dict) -> str:
    """One-line output label for a node card, tolerant of any node type."""
    if "error" in out:
        return str(out["error"])
    if "ticket" in out:
        ticket = out["ticket"] or {}
        return f"{ticket.get('side', '?')} {ticket.get('symbol', '?')}"
    for key in ("price", "value", "regime", "summary", "risk_on"):
        if key in out:
            value = out[key]
            return f"{key} {value:.2f}" if isinstance(value, (int, float)) else str(value)
    return "—"


def deploy(request: dict) -> dict:
    _state["deployed"] = request
    return {"deployed": True, "nodes": len(request["nodes"]), "edges": len(request["edges"])}


def last_execution() -> dict | None:
    return _state["last_execution"]


def execute_active_workflow() -> dict:
    """Run the deployed workflow, routing any ticket through the risk gate.

    Called by the scheduler, so the NODE screen is no longer click-only: the
    graph executes on a cadence and can only trade through RiskAgent.
    """
    from .store import active_workflow
    from .trading import route_ticket

    workflow = active_workflow()
    if workflow is None:
        return {"status": "idle", "reason": "no deployed workflow", "workflow": None, "trade": None, "result": None}

    result = execute_graph(workflow["graph"])
    trade = route_ticket(result["ticket"]) if result.get("ticket") else None

    if trade is None:
        status = "no-ticket"
    elif not trade["approved"]:
        status = "rejected"
    elif trade["fill"] and trade["fill"]["status"] in {"filled", "accepted"}:
        status = trade["fill"]["status"]
    else:
        status = "rejected"

    return {
        "status": status,
        "workflow": workflow["name"],
        "symbol": workflow["symbol"],
        "result": result,
        "trade": trade,
    }