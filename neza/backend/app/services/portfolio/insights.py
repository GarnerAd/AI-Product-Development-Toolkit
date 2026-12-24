"""The PORT screen's AI insights: one paragraph about the book.

Feeds the overview's KPIs and positions — plus the exit-plan levels for the
broker book — into `deepseek.portfolio_brief`, which falls back to a
deterministic sentence when no LLM key is configured or the call fails.
"""
from __future__ import annotations

from ..llm.deepseek import portfolio_brief


def _plans_by_symbol() -> dict[str, dict]:
    from .. import exit_plan

    return {
        str(plan["symbol"]).replace("/", "").upper(): plan
        for plan in exit_plan.list_plans()
    }


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def portfolio_insights(key: str = "@broker") -> dict:
    from . import manager

    overview = manager.overview(key)
    if overview.get("empty") or overview.get("error"):
        note = overview.get("note") or overview.get("error") or "Nothing to summarise yet."
        return {"key": key, "text": note, "source": "empty"}

    kpis = overview.get("kpis") or {}
    nav = kpis.get("nav") or {}
    today = kpis.get("today") or {}
    unreal = kpis.get("unrealized") or {}
    ytd = kpis.get("ytd_return") or {}

    plans = _plans_by_symbol() if key in (None, "", "@broker") else {}
    positions: list[dict] = []
    nearest: dict | None = None
    for pos in (overview.get("positions") or [])[:10]:
        symbol = str(pos.get("symbol") or "")
        row: dict = {
            "symbol": symbol,
            "weight_pct": round(float(pos.get("weight") or 0.0) * 100.0, 1),
            "unrealized": round(float(pos.get("unrealized") or 0.0), 2),
        }
        plan = plans.get(symbol.replace("/", "").upper())
        px = _num(pos.get("last_price")) or 0.0
        if plan and px > 0:
            away = round((float(plan["stop"]) / px - 1.0) * 100.0, 1)
            row["stop_away_pct"] = away
            row["target_away_pct"] = round((float(plan["target"]) / px - 1.0) * 100.0, 1)
            if nearest is None or abs(away) < abs(nearest["away_pct"]):
                nearest = {"symbol": symbol, "away_pct": away}
        positions.append(row)

    # The overview mixes units (today.pct is already a percent, the rest are
    # fractions); normalise everything to percent before the model sees it.
    context = {
        "nav": _num(nav.get("value")),
        "cash": _num(nav.get("cash")),
        "today_pct": _num(today.get("pct")),
        "unrealized_pct": round((_num(unreal.get("pct")) or 0.0) * 100.0, 2),
        "ytd_pct": round((_num(ytd.get("value")) or 0.0) * 100.0, 2),
        "benchmark_pct": round((_num(ytd.get("benchmark")) or 0.0) * 100.0, 2),
        "positions": positions,
        "nearest_stop": nearest,
    }
    brief = portfolio_brief(context)
    return {"key": key, "text": brief["text"], "source": brief["source"], "context": context}
