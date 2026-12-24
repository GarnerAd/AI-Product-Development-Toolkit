"""Agent endpoints: dashboard, decision log, and the kill switch."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Request

from ...agents.orchestrator import Orchestrator
from ...config import get_settings
from ...schemas.agent import LoopResult
from ...services.control import activate_kill_switch, is_kill_switch_active, reset_kill_switch

router = APIRouter()

ROLE_NAMES = {
    "analyst": "MarketAnalystAgent",
    "strategy": "StrategyAgent",
    "decision": "DecisionAgent",
    "risk": "RiskAgent",
    "execution": "ExecutionAgent",
    "monitor": "MonitorAgent",
    "manager": "PositionManagerAgent",
}

# Order the cards read in: who forms the view, who owns the book, who decides.
ROLE_ORDER = ("analyst", "strategy", "decision", "risk", "manager", "execution", "monitor")


def _iso_utc(value: datetime | None) -> str | None:
    """Emit an unambiguous UTC instant for the browser.

    SQLite stores these columns naive and UTC, so `str(row.ts)` produced
    "2026-12-14 18:30:25.929397", which V8 parses as the viewer's *local* time
    — every timestamp on the AGENTS screen came out shifted by their offset.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _summarize(role_value: str, payload: dict) -> str:
    # Peer-to-peer traffic (Decision ↔ Risk) is logged with a `note` and a
    # recipient; it is the transcript of the agents negotiating, so it reads as
    # a message rather than as an agent's output.
    if payload.get("note"):
        target = payload.get("to")
        return f"→ {target}: {payload['note']}" if target else str(payload["note"])
    if role_value == "analyst":
        report = payload.get("report", {})
        return report.get("rationale") or report.get("regime", "—")
    if role_value == "strategy":
        proposals = payload.get("proposals", [])
        passed = sum(1 for p in proposals if p.get("backtest_passed"))
        return f"{passed}/{len(proposals)} proposals passed the gate"
    if role_value == "decision":
        decision = payload.get("decision")
        if not decision:
            return "vetoed — no trade"
        return (
            f"{decision.get('side')} {decision.get('symbol')} ×{decision.get('quantity')} "
            f"@ {decision.get('price')}"
        )
    if role_value == "risk":
        if "gate" in payload:
            return str(payload.get("gate"))
        risk = payload.get("risk") or {}
        verdict = "APPROVED" if risk.get("approved") else "REJECTED"
        return f"{verdict} — {'; '.join(risk.get('reasons', [])[:2])}"
    if role_value == "execution":
        fill = payload.get("fill", {})
        return f"{fill.get('status')} {fill.get('symbol', '')} ×{fill.get('quantity', '')} @ {fill.get('fill_price', '—')}"
    if role_value == "manager":
        actions = payload.get("actions") or []
        if not actions:
            return "no open position needed action"
        return " · ".join(
            f"{a.get('action')} {a.get('symbol')}"
            + (f" ×{a.get('quantity')}" if a.get("quantity") else "")
            + (f" @ {a.get('stop')}" if a.get("action") in ("trail", "breakeven", "protect") else "")
            for a in actions[:3]
        )
    if role_value == "monitor":
        return payload.get("summary", {}).get("note", "—")
    return "—"


@router.post("/run", response_model=LoopResult)
def run_loop() -> LoopResult:
    return Orchestrator().run_loop()


@router.get("/dashboard")
def dashboard(request: Request) -> dict:
    from ...db import get_session
    from ...db.models import AgentMessage, Trade

    session = get_session()

    agents = []
    for role_value in ROLE_ORDER:
        row = (
            session.query(AgentMessage)
            .filter(AgentMessage.role == role_value, AgentMessage.kind == "output")
            .order_by(AgentMessage.id.desc())
            .first()
        )
        payload = json.loads(row.payload_json) if row else {}
        agents.append({
            "role": role_value,
            "agent_name": row.agent_name if row else ROLE_NAMES[role_value],
            "ts": _iso_utc(row.ts) if row else None,
            "summary": _summarize(role_value, payload),
        })

    log_rows = (
        session.query(AgentMessage)
        # `message` is the peer-to-peer transcript (Decision ↔ Risk), `output`
        # is an agent reporting its own result. Both belong in the live log —
        # showing only outputs hid the negotiation that produced the decision.
        .filter(AgentMessage.kind.in_(("output", "message")), AgentMessage.role.in_(list(ROLE_NAMES)))
        .order_by(AgentMessage.id.desc())
        .limit(40)
        .all()
    )
    log = []
    for r in log_rows:
        p = json.loads(r.payload_json)
        item = {"ts": _iso_utc(r.ts), "role": r.role, "agent_name": r.agent_name, "summary": _summarize(r.role, p), "approved": None}
        if r.role == "risk":
            item["approved"] = (p.get("risk") or {}).get("approved")
        log.append(item)

    trades = session.query(Trade).order_by(Trade.id.desc()).limit(50).all()
    trade_rows = [
        {"id": t.id, "ts": _iso_utc(t.ts), "symbol": t.symbol, "side": t.side, "quantity": t.quantity, "price": t.price, "strategy": t.strategy, "run_id": t.run_id}
        for t in trades
    ]
    by_strategy: dict[str, int] = {}
    by_side: dict[str, int] = {"buy": 0, "sell": 0}
    for t in trades:
        key = t.strategy or "unknown"
        by_strategy[key] = by_strategy.get(key, 0) + 1
        by_side[t.side] = by_side.get(t.side, 0) + 1

    risk_rows = session.query(AgentMessage).filter(AgentMessage.role == "risk", AgentMessage.kind == "output").all()
    approved = sum(1 for r in risk_rows if (json.loads(r.payload_json).get("risk") or {}).get("approved"))
    rejected = len(risk_rows) - approved
    session.close()

    # TRADING_MODE=LIVE in .env only says live is permitted; the runtime switch
    # says whether orders actually go there. A switch that is off means paper,
    # and the AGENTS header should not shout LIVE over a paper book.
    mode = get_settings().trading_mode
    if mode == "LIVE" and not getattr(request.app.state, "live_trading_enabled", False):
        mode = "PAPER"

    return {
        "mode": mode,
        "kill_switch": is_kill_switch_active(),
        "agents": agents,
        "log": log,
        "performance": {
            "total_trades": len(trades),
            "by_strategy": by_strategy,
            "by_side": by_side,
            "risk_approvals": approved,
            "risk_rejections": rejected,
        },
        "trades": trade_rows,
    }


@router.post("/kill-switch")
def kill_switch(reason: str = "manual", flatten: bool = True) -> dict:
    """Arm the kill switch. Pass `flatten=false` to skip broker liquidation."""
    return activate_kill_switch(reason, flatten=flatten)


@router.post("/kill-switch/reset")
def kill_switch_reset() -> dict:
    return reset_kill_switch()


@router.get("/recent-trades")
def recent_trades() -> dict:
    from ...db import get_session
    from ...db.models import Trade

    session = get_session()
    rows = session.query(Trade).order_by(Trade.id.desc()).limit(20).all()
    session.close()
    return {
        "trades": [
            {"id": t.id, "run_id": t.run_id, "symbol": t.symbol, "side": t.side, "quantity": t.quantity, "price": t.price, "strategy": t.strategy, "ts": str(t.ts)}
            for t in rows
        ]
    }