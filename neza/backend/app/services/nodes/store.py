"""Persistence for NODE-screen workflow graphs.

The editor previously held graphs only in React state, so a refresh lost them and
nothing could be scheduled. These helpers store a graph by name and mark at most
one as deployed for the scheduler to run.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from ...db import get_session
from ...db.models import Workflow as WorkflowRow

DEFAULT_NAME = "default"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _payload(row: WorkflowRow) -> dict:
    return {
        "name": row.name,
        "symbol": row.symbol,
        "graph": json.loads(row.graph_json or "{}"),
        "deployed": bool(row.deployed),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def save_workflow(name: str, graph: dict) -> dict:
    """Create or replace a workflow by name."""
    session = get_session()
    try:
        row = session.query(WorkflowRow).filter_by(name=name).one_or_none()
        if row is None:
            row = WorkflowRow(name=name, created_at=_now())
            session.add(row)
        row.symbol = graph.get("symbol", "KO")
        row.graph_json = json.dumps(graph)
        row.updated_at = _now()
        session.commit()
        return _payload(row)
    finally:
        session.close()


def deploy_workflow(name: str, deployed: bool = True) -> dict | None:
    """Deploy (or retire) a workflow. Only one can be deployed at a time."""
    session = get_session()
    try:
        row = session.query(WorkflowRow).filter_by(name=name).one_or_none()
        if row is None:
            return None
        if deployed:
            session.query(WorkflowRow).filter(WorkflowRow.name != name).update({"deployed": 0})
        row.deployed = 1 if deployed else 0
        row.updated_at = _now()
        session.commit()
        return _payload(row)
    finally:
        session.close()


def get_workflow(name: str) -> dict | None:
    session = get_session()
    try:
        row = session.query(WorkflowRow).filter_by(name=name).one_or_none()
        return _payload(row) if row else None
    finally:
        session.close()


def list_workflows() -> list[dict]:
    session = get_session()
    try:
        return [_payload(row) for row in session.query(WorkflowRow).order_by(WorkflowRow.name).all()]
    finally:
        session.close()


def active_workflow() -> dict | None:
    """The deployed workflow, or None when nothing is scheduled."""
    session = get_session()
    try:
        row = session.query(WorkflowRow).filter_by(deployed=1).first()
        return _payload(row) if row else None
    finally:
        session.close()
