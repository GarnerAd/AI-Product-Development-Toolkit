"""Workflow node schemas for the NODE editor."""
from __future__ import annotations

from pydantic import BaseModel, Field


class GraphNode(BaseModel):
    id: str
    type: str
    params: dict = Field(default_factory=dict)
    position: dict = Field(default_factory=lambda: {"x": 0, "y": 0})


class GraphEdge(BaseModel):
    source: str
    target: str


class ExecuteRequest(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    symbol: str = "KO"


class SaveWorkflowRequest(ExecuteRequest):
    """A graph plus the name it is stored (and deployed) under."""

    name: str = "default"


class NodeResult(BaseModel):
    id: str
    type: str
    status: str
    latency_ms: float
    output: dict


class Ticket(BaseModel):
    symbol: str
    side: str
    quantity: int
    price: float
    size_pct: float


class ExecuteResponse(BaseModel):
    results: list[NodeResult]
    ticket: Ticket | None = None
    summary: str
    error: str | None = None