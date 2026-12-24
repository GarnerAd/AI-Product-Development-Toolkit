"""Market endpoints — live data with a deterministic offline fallback.

Sources: yfinance (equities/FX/commodities/yields/vol), FRED (macro), RSS news
(the wire), Alpaca (per-symbol news, daily bars).
Routes are synchronous (`def`) so FastAPI offloads blocking provider calls to an
internal threadpool.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from ...schemas.market import Timeframe
from ...services.market_data.provider import get_provider

router = APIRouter()


@router.get("/research/{symbol}")
def research(symbol: str) -> dict:
    """Phase 13: live equity fundamentals + analyst view for one ticker."""
    from ...services.market_data.equity_research import research as _research

    return _research(symbol)


@router.get("/candles/{symbol}")
def candles(symbol: str, period: str = Query("1y"), interval: str = Query("1d")) -> dict:
    """OHLCV history for the candlestick chart; `interval` picks intraday bars."""
    from ...services.market_data.equity_research import candles as _candles
    from ...services.market_data.equity_research import intraday_candles

    if interval in ("5m", "15m", "1h"):
        return intraday_candles(symbol, interval)
    return _candles(symbol, period)


@router.get("/options/chain/{underlying}")
def options_chain(underlying: str) -> dict:
    """Option chain for an underlying: expiry → right → contracts with quotes.

    Read-only market data from Alpaca's snapshots endpoint. No orders are
    placed here; options execution is not wired yet (see
    services/market_data/options.py).
    """
    from ...services.market_data.options import option_chain_by_expiry

    return {
        "underlying": underlying.strip().upper(),
        "chain": option_chain_by_expiry(underlying),
    }


@router.get("/technicals/{symbol}")
def technicals(symbol: str) -> dict:
    """Phase 13: indicators computed from cached daily bars."""
    from ...services.market_data.equity_research import technicals as _technicals

    return _technicals(symbol)


@router.get("/relationships/{symbol}")
def relationships(symbol: str) -> dict:
    """Phase 13: 60-session return correlation vs the universe and sector ETFs."""
    from ...services.market_data.equity_research import relationships as _relationships

    return _relationships(symbol)


@router.get("/filings/{symbol}")
def filings(symbol: str) -> dict:
    """Phase 13: recent SEC filings for one ticker."""
    from ...services.market_data.equity_research import filings as _filings

    return _filings(symbol)


@router.get("/news/{symbol}")
def news(symbol: str, limit: int = Query(20, ge=1, le=50)) -> dict:
    """Phase 13: recent per-symbol headlines from Alpaca's news feed."""
    from ...services.market_data.equity_research import news as _news

    return _news(symbol, limit)


@router.get("/overview")
def overview(timeframe: str = Query("1D")) -> dict:
    try:
        tf = Timeframe(timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"unknown timeframe: {timeframe}") from exc
    return get_provider().overview(tf).model_dump(mode="json")


@router.get("/sovereign")
def sovereign() -> dict:
    return get_provider().sovereign()


@router.get("/sovereigns")
def sovereigns() -> dict:
    """Phase 15: sovereign bonds list view."""
    from ...services.market_data.sovereign_bonds import get_sovereign_provider

    return get_sovereign_provider().list_sovereigns().model_dump(mode="json")


@router.get("/sovereigns/{country}")
def sovereign_detail(country: str) -> dict:
    """Phase 15: sovereign bonds detail (ISO3 or name)."""
    from ...services.market_data.sovereign_bonds import get_sovereign_provider

    detail = get_sovereign_provider().detail(country)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"unknown sovereign: {country}")
    return detail.model_dump(mode="json")


@router.get("/macro")
def macro() -> dict:
    return get_provider().macro()


@router.get("/ticker-chips")
def ticker_chips() -> dict:
    return {"chips": [c.model_dump() for c in get_provider().ticker_chips()]}


@router.get("/news-wire")
def news_wire(
    count: int = Query(10, ge=1, le=50),
    sentiment: bool = Query(False),
) -> dict:
    items = get_provider().news(count)
    payloads = [n.model_dump() for n in items]
    if sentiment:
        from ...services.market_data.news_sentiment import score_headlines

        polarities = score_headlines([p["headline"] for p in payloads])
        for payload, pol in zip(payloads, polarities):
            payload["polarity"] = pol
    return {"items": payloads}