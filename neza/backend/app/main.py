"""FastAPI application entry point.

Builds the app, wires middleware, and mounts the REST routers and the
WebSocket streaming endpoint. The lifespan initialises the database,
    scheduler, broker connection, and persistent Alpaca execution/market-data
    streams.
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api.auth import ApiTokenMiddleware
from .api.routes import agents, backtest, broker, economy, markets, nodes, portfolio, system
from .api.ws import router as ws_router
from .config import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown hooks.

    Initialises SQLite, the scheduler, the broker singleton (verified against
    Alpaca at startup), and persistent Alpaca execution/market-data streams.
    """
    settings = get_settings()
    app.state.settings = settings
    # Before anything else logs: until a handler exists, every record below
    # WARNING is dropped, which is why a silent scheduler could stay silent.
    from .logging_setup import configure_logging

    configure_logging(settings.log_level)
    # Said once, at startup, because the answer is not visible from the
    # dashboard: a served-from-uvicorn API is on the whole Wi-Fi, and whether it
    # asks for a token is one line of .env that nobody re-reads.
    if settings.api_token.strip():
        logger.info("API token required on /api and /ws")
    else:
        logger.warning(
            "API_TOKEN is not set: every /api route, including the ones that "
            "place orders, answers anyone who can reach this host. Set "
            "API_TOKEN in neza/.env to close it."
        )
    from .db import init_db

    init_db()

    app.state.scheduler = None
    if settings.enable_scheduler:
        from .scheduler import Scheduler

        app.state.scheduler = Scheduler()
        app.state.scheduler.start()

    # --- Broker: singleton, verified at startup ---------------------------
    app.state.broker = None
    app.state.broker_connected = False
    app.state.broker_account = None
    app.state.broker_checked_at = None
    app.state.live_trading_enabled = False
    app.state.stream = None
    app.state.market_data_stream = None
    from .brokers import get_broker

    broker = get_broker()
    app.state.broker = broker

    # Load live-trading flag from persistent SystemFlag table
    try:
        from .db import get_session
        from .db.models import SystemFlag

        session = get_session()
        try:
            flag = session.get(SystemFlag, "live_trading_enabled")
            if flag is not None and flag.value.lower() == "true":
                # The persisted flag is an operator's past decision, not current
                # authority. Re-check the environment, so a restart after the keys
                # or TRADING_MODE were pulled back cannot resume live routing.
                from .services.live_guard import live_blockers

                blockers = live_blockers(settings)
                if blockers:
                    logger.error(
                        "Live trading is flagged on but NOT authorised (%s). "
                        "Staying on the paper API.",
                        "; ".join(blockers),
                    )
                else:
                    app.state.live_trading_enabled = True
                    if broker and hasattr(broker, "live_enabled"):
                        broker.live_enabled = True
                    logger.warning(
                        "LIVE TRADING ENABLED — orders route to Alpaca's LIVE API with "
                        "real money. The kill switch flattens every position."
                    )
        finally:
            session.close()
    except Exception as exc:
        logger.warning("Could not load live-trading flag: %s", exc)

    if broker.is_available():
        try:
            account = await asyncio.to_thread(broker.get_account)
            app.state.broker_connected = True
            app.state.broker_account = {
                "cash": account.cash,
                "equity": account.equity,
                "buying_power": account.buying_power,
            }
            app.state.broker_checked_at = time.time()
            logger.info(
                "Broker connected: %s, mode=%s, equity=%s",
                broker.name,
                # The switch, not TRADING_MODE: TRADING_MODE=LIVE only permits
                # live routing. Logging it as the current mode reads as if real
                # money were at risk while every order goes to the paper host.
                "LIVE" if getattr(app.state, "live_trading_enabled", False) else "PAPER",
                account.equity,
            )
        except Exception as exc:
            app.state.broker_connected = False
            app.state.broker_account = None
            app.state.broker_checked_at = time.time()
            logger.warning("Broker connection failed at startup: %s", exc)
    else:
        app.state.broker_checked_at = time.time()

    # --- Streams: execution/account plus live Alpaca stock prices ----------
    from .services.broker_stream import BrokerStream
    from .services.market_data.alpaca_stream import AlpacaMarketDataStream
    from .services.market_data.crypto_stream import AlpacaCryptoFeed

    stream = BrokerStream()
    app.state.stream = stream
    await stream.start()

    # A fill or account change makes the cached book stale, so the UI reflects
    # it on the next tick instead of waiting for the cache to expire.
    def _on_broker_event(event: dict) -> None:
        if event.get("type") in ("trade_updates", "account_update"):
            from .services import broker_book

            broker_book.invalidate()

    stream.add_callback(_on_broker_event)
    app.state.market_data_stream = AlpacaMarketDataStream()
    await app.state.market_data_stream.start()
    # Crypto keeps the tape alive when US equities are closed. Polled over REST
    # because Alpaca's Basic plan allows only one market-data WebSocket, and the
    # equity stream holds it.
    app.state.crypto_stream = AlpacaCryptoFeed()
    await app.state.crypto_stream.start()
    logger.info("Broker and market-data stream tasks started")

    yield

    if app.state.stream is not None:
        await app.state.stream.stop()
    if app.state.market_data_stream is not None:
        await app.state.market_data_stream.stop()
    if getattr(app.state, "crypto_stream", None) is not None:
        await app.state.crypto_stream.stop()
    if app.state.scheduler is not None:
        app.state.scheduler.shutdown()
    from .brokers import shutdown_broker

    shutdown_broker()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Autonomous multi-agent trading terminal",
        lifespan=lifespan,
    )

    # Middleware added later wraps the ones before it, so the token guard goes
    # on first and CORS ends up outermost — a browser preflight carries no
    # credentials and has to be answered before the guard could refuse it.
    app.add_middleware(ApiTokenMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(system.router, prefix="/api/system", tags=["system"])
    app.include_router(markets.router, prefix="/api/markets", tags=["markets"])
    app.include_router(economy.router, prefix="/api/economy", tags=["economy"])
    app.include_router(backtest.router, prefix="/api/backtest", tags=["backtest"])
    app.include_router(portfolio.router, prefix="/api/portfolio", tags=["portfolio"])
    app.include_router(broker.router, prefix="/api/broker", tags=["broker"])
    app.include_router(agents.router, prefix="/api/agents", tags=["agents"])
    app.include_router(nodes.router, prefix="/api/nodes", tags=["nodes"])
    app.include_router(ws_router)

    _mount_frontend(app)

    return app


# Built dashboard (`npm run build` → frontend/dist). In development Vite serves
# the source on :5173 and proxies /api + /ws here: 66 unbundled module requests
# plus a WebSocket upgrade through a proxy. A phone cannot hold that — iOS
# Safari caps at six connections per host, so the /ws upgrade queues behind the
# module fetches and the dashboard shows OFFLINE while the page still renders.
# Serving the bundle from this process leaves the phone one origin, three
# requests and a WebSocket straight into uvicorn.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built dashboard when there is one; stay API-only otherwise.

    Registered last, so /api/**, /ws, /docs and /openapi.json keep resolving to
    their own routes. The catch-all exists for client-side routes (and any
    asset fetched by a bare path), never to answer an unknown API call.
    """
    index = FRONTEND_DIST / "index.html"
    if not index.is_file():
        logger.info("frontend/dist not built — serving the API only")
        return

    root = FRONTEND_DIST.resolve()
    assets = root / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        if full_path.startswith(("api/", "ws")):
            raise HTTPException(status_code=404, detail="Not Found")
        if full_path:
            candidate = (root / full_path).resolve()
            # A real file wins over the fallback, but a traversal attempt
            # (`../.env`) is just another unknown path.
            if candidate.is_relative_to(root) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index)


app = create_app()