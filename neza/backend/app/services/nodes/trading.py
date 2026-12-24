"""Route a workflow ticket through the deterministic risk gate.

Graphs may size an order, but they must never reach a broker directly — that
would bypass the RiskAgent, which is the platform's core safety invariant. This
module is the only path from a NODE workflow to an order.
"""
from __future__ import annotations

from ...schemas.agent import RiskContext, Side, TradeDecision


def _stop_for(side: Side, price: float) -> float:
    """Protective stop required by the risk limits (5% away from entry)."""
    return round(price * (0.95 if side is Side.BUY else 1.05), 2)


def route_ticket(
    ticket: dict,
    *,
    market_open: bool | None = None,
    portfolio=None,
    market=None,
) -> dict:
    """Run a staged ticket through RiskAgent, executing only if approved.

    `portfolio` and `market` default to the live book; tests inject fixtures so
    the routing logic can be exercised without a broker or a data provider.
    """
    from ..control import is_kill_switch_active

    from ...agents.execution import ExecutionAgent
    from ...agents.orchestrator import live_market, live_portfolio
    from ...agents.risk import RiskAgent
    from .. import broker_book

    symbol = str(ticket["symbol"])
    side = Side(ticket["side"])

    if is_kill_switch_active():
        return {
            "approved": False,
            "halted": True,
            "reason": "kill switch active",
            "decision": None,
            "risk": None,
            "fill": None,
        }

    # The live book and live snapshot, for the same reason the agent loop uses
    # them: the demo $1M portfolio approved a $48k BTC order on a $653 balance.
    portfolio = portfolio or live_portfolio()
    market = market or live_market(market_open)
    quote = market.quotes.get(symbol, {})
    price = float(quote.get("price") or ticket["price"])

    decision = TradeDecision(
        symbol=symbol,
        sector="Unclassified",
        strategy_id="node_workflow",
        side=side,
        quantity=float(ticket["quantity"]),
        price=price,
        stop_loss=_stop_for(side, price),
        confidence=0.5,
        rationale="scheduled node workflow ticket",
    )

    # RiskAgent checks exposure but not free cash, so state that limit here
    # rather than letting the broker reject it after the fact.
    try:
        buying_power = float(broker_book.snapshot()["account"].buying_power)
    except Exception:  # noqa: BLE001 — unknown book: let the broker decide
        buying_power = None
    notional = decision.quantity * price
    if side is Side.BUY and buying_power is not None and notional > buying_power:
        return {
            "approved": False,
            "halted": False,
            "reason": f"order value {notional:,.2f} exceeds buying power {buying_power:,.2f}",
            "decision": decision.model_dump(),
            "risk": None,
            "fill": None,
        }

    ctx = RiskContext(
        nav=portfolio.nav,
        positions=portfolio.positions,
        daily_pnl=portfolio.daily_pnl,
        drawdown=portfolio.drawdown,
        trades_today=portfolio.trades_today,
        market_open=market.market_open or "/" in symbol,
        avg_volume=int(quote.get("avg_volume", 0)),
        last_price=price,
    )

    risk = RiskAgent().check(decision, ctx)
    if not risk.approved:
        return {
            "approved": False,
            "halted": risk.halt_trading,
            "reason": "; ".join(risk.reasons) or "rejected by risk gate",
            "decision": decision.model_dump(),
            "risk": risk.model_dump(),
            "fill": None,
        }

    fill = ExecutionAgent().execute(risk, price)
    return {
        "approved": True,
        "halted": False,
        "reason": None,
        "decision": decision.model_dump(),
        "risk": risk.model_dump(),
        "fill": fill.model_dump(),
    }
