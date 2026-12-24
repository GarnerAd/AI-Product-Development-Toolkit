"""Portfolio endpoints for the PORT screen."""
from __future__ import annotations

from fastapi import APIRouter, Body

from ...schemas.portfolio import PortfolioOverview, TradePnlResult
from ...services.portfolio import live_risk, manager, service, trade_pl

router = APIRouter()


@router.get("/overview", response_model=PortfolioOverview)
def overview() -> dict:
    return service.overview()


@router.get("/attribution")
def attribution() -> dict:
    """Attribution for the real broker book, falling back to the demo book.

    Returns `source: "broker" | "demo"` so the screen can say which it is.
    """
    return service.live_attribution()


@router.get("/risk")
def risk() -> dict:
    """VaR, Kupiec calibration and crisis stress for the real book.

    `source: "demo"` means the broker could not be reached and the screen should
    keep showing the demo payload it already has.
    """
    return live_risk.live_risk()


# --- Phase 12: multi-portfolio manager ----------------------------------

@router.get("/portfolios")
def portfolios() -> dict:
    return {"portfolios": manager.list_portfolios()}


@router.post("/portfolios")
def create_portfolio(body: dict = Body(...)) -> dict:
    return manager.create_portfolio(body.get("name", ""))


@router.delete("/portfolios/{name}")
def delete_portfolio(name: str) -> dict:
    return manager.delete_portfolio(name)


@router.post("/portfolios/{name}/import")
def import_portfolio(name: str, body: dict = Body(...)) -> dict:
    return manager.import_csv(name, body.get("csv", ""))


@router.get("/portfolios/{key}/overview")
def portfolio_overview(key: str) -> dict:
    """Full KPI ribbon + series + allocation + limits for one portfolio.

    `key == "@broker"` returns the live Alpaca paper account; anything else is a
    persisted (manual/CSV) portfolio.
    """
    return manager.overview(key)


@router.post("/portfolios/{name}/transactions")
def record_transaction(name: str, body: dict = Body(...)) -> dict:
    return manager.record_transaction(
        name,
        body.get("side", ""),
        body.get("symbol", ""),
        body.get("quantity", 0),
        body.get("price", 0),
    )


@router.get("/portfolios/{name}/lots")
def lots(name: str) -> dict:
    return manager.lots(name)


@router.get("/portfolios/{name}/transactions")
def transactions(name: str) -> dict:
    return manager.transactions(name)


@router.get("/portfolios/{key}/trade-pnl", response_model=TradePnlResult)
def trade_pnl(key: str) -> dict:
    """What each trade made or lost: FIFO-matched closed trades plus the open ones.

    `key == "@broker"` replays the live account's filled orders (both sides of
    every trade); anything else replays that ledger's transaction log. Open
    positions are returned separately as unrealised P&L.
    """
    return trade_pl.trade_pl(key)


@router.get("/exit-plans")
def exit_plans() -> dict:
    """Stop-loss and take-profit levels for every open position.

    The PositionManager writes one exit plan per entry; the dashboard overlays
    these on the position's chart. A symbol without a plan simply has no lines.
    """
    from ...services import exit_plan

    return {"plans": exit_plan.list_plans()}


@router.get("/portfolios/{key}/insights")
def portfolio_insights(key: str) -> dict:
    """AI read of the book: exposure, P&L and the nearest exit level.

    Uses the configured LLM with a deterministic fallback, so the button works
    with or without a key.
    """
    from ...services.portfolio import insights

    return insights.portfolio_insights(key)