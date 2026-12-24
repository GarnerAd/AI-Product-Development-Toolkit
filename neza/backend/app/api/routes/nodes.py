"""Workflow-graph endpoints for the NODE editor."""
from __future__ import annotations

import json
from queue import Queue
from threading import Thread

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ...schemas.node import ExecuteRequest, SaveWorkflowRequest
from ...services.nodes.executor import (
    deploy,
    execute_active_workflow,
    execute_graph,
    last_execution,
)
from ...services.nodes.nodes import NODE_LIBRARY
from ...services.nodes.store import (
    DEFAULT_NAME,
    active_workflow,
    deploy_workflow,
    list_workflows,
    save_workflow,
)

router = APIRouter()


@router.get("/library")
def library() -> dict:
    return {
        "library": [
            {
                "type": t,
                "label": spec["label"],
                "category": spec.get("category", "OTHER"),
                "icon": spec.get("icon", "·"),
                "modeled_ms": spec.get("modeled_ms", 0.0),
                "description": spec["description"],
                "default_params": spec["default_params"],
            }
            for t, spec in NODE_LIBRARY.items()
        ]
    }


@router.post("/execute")
def execute(req: ExecuteRequest) -> dict:
    return execute_graph(req.model_dump())


@router.post("/execute/stream")
def execute_stream(req: ExecuteRequest) -> StreamingResponse:
    """Same run as /execute, streamed event-by-event as nodes actually finish.

    The graph runs in a worker thread so the SSE response can flush between
    nodes; the events are real timings, not a client-side animation.
    """
    queue: Queue = Queue()
    payload = req.model_dump()

    def worker() -> None:
        try:
            execute_graph(payload, on_event=queue.put)
        except Exception as exc:  # noqa: BLE001 — surface it to the stream
            queue.put({"type": "error", "message": str(exc)})
        finally:
            queue.put(None)

    Thread(target=worker, daemon=True).start()

    def events():
        while True:
            item = queue.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/deploy")
def deploy_graph(req: ExecuteRequest) -> dict:
    """Persist the graph as the default workflow and schedule it."""
    save_workflow(DEFAULT_NAME, req.model_dump())
    deploy_workflow(DEFAULT_NAME, True)
    result = deploy(req.model_dump())
    return {**result, "name": DEFAULT_NAME}


@router.get("/monitor")
def monitor() -> dict:
    return last_execution() or {"results": [], "ticket": None, "summary": "workflow not executed yet", "error": None}


@router.get("/ticket")
def ticket() -> dict:
    execution = last_execution()
    return {"ticket": execution["ticket"] if execution else None}


@router.get("/workflows")
def workflows() -> dict:
    return {"workflows": list_workflows()}


@router.get("/workflows/active")
def active() -> dict:
    return {"workflow": active_workflow()}


@router.post("/workflows")
def create_workflow(req: SaveWorkflowRequest) -> dict:
    graph = req.model_dump(exclude={"name"})
    return save_workflow(req.name or DEFAULT_NAME, graph)


@router.post("/workflows/run")
def run_active_workflow() -> dict:
    """Execute the deployed workflow now, through the risk gate."""
    return execute_active_workflow()


@router.post("/workflows/{name}/deploy")
def set_deployment(name: str, body: dict | None = None) -> dict:
    deployed = True if body is None else bool(body.get("deployed", True))
    row = deploy_workflow(name, deployed)
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown workflow: {name}")
    return row