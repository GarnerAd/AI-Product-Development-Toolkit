"""Global Economy endpoints — IMF WEO indicators and UN Comtrade goods trade.

Both feeds are keyless public APIs, so the payload carries its own provenance
(`source`, `as_of`, and the country list) and the screen prints that where a
"simulated series" disclaimer used to sit. An unreachable feed with no snapshot
is a 503: the screen says there is no data rather than drawing numbers nobody
published.

Routes are synchronous (`def`) like the rest of the API, so FastAPI runs the
blocking fetch in its threadpool.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from ...services.market_data import world_economy
from ...services.market_data.yfinance_client import ProviderUnavailable

router = APIRouter()


@router.get("/indicators")
def indicators() -> dict:
    """Six WEO indicators × 20 countries × every year, in one document."""
    try:
        return world_economy.indicators()
    except ProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/trade")
def trade(year: int | None = Query(None, ge=1990, le=2100)) -> dict:
    """Bilateral goods exports for one year; omitted → latest year with rows."""
    try:
        return world_economy.trade(year)
    except ProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
