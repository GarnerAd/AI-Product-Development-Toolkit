# Neza

Neza is an original, autonomous, multi-agent trading terminal and trading bot.
The UI is a dark, Bloomberg-inspired terminal; the backend is a Python/FastAPI
service that runs a team of cooperating agents behind a central orchestrator.

> **Safety first.** The bot runs in **PAPER** mode by default. Live trading
> needs `ENABLE_LIVE=true` **and** `TRADING_MODE=LIVE` — both are enforced by
> `services/live_guard.py`, so the dashboard toggle cannot route real orders on
> its own, and a persisted "live" flag is re-checked against the environment on
> every restart. `make preflight` reports which Alpaca host accepts your keys
> and what still blocks live trading, without placing an order. A deterministic
> `RiskAgent` (not an LLM) sits between every trade decision and order placement
> and cannot be overridden.

## Stack

| Layer | Tech |
| --- | --- |
| Backend | Python 3.11, FastAPI, WebSockets, SQLAlchemy + SQLite, APScheduler, Pydantic |
| Quant | pandas, numpy, scipy, hmmlearn, pandas_market_calendars |
| Data | yfinance, FRED, ccxt (optional), news RSS/API |
| LLM | DeepSeek (reasoning / summaries / idea generation only) |
| Brokers | abstract `Broker` interface → Alpaca (US, paper first), Interactive Brokers (later) |
| Frontend | React + Vite + TypeScript + Tailwind |

## Layout

```
neza/
├── backend/     FastAPI app, services, agents, brokers, tests
├── frontend/    React shell and screens
├── scripts/     bootstrap, dev servers, launchd supervision, sweeps, preflight
└── .env.example every key, documented — never commit real values
```

## Screens

Nine tabs: **MKTS** (live tape, index table, heatmap, macro prints, FX and
commodities, symbol focus, trade ticket), **BTST** (metric cards, strategy lab,
parameter sweep, anti-overfit gate, vol surface), **PORT** (broker book, NAV
cards, VaR, stress, attribution, per-trade P&L), **NODE** (graph editor wired to
data, signals and orders), **AGENTS** (dashboard, kill switch, alerts), **NEWS**
(headlines with sentiment), **RSCH** (one ticker: overview, financials,
quality, valuation, relationships, filings, news, technicals, risk, options,
macro, quant lab), **ECON** (global economy) and **SOV** (sovereign bonds).

The RSCH **Options** tab is the read-only chain:
`GET /api/markets/options/chain/{underlying}` returns each expiry's calls and
puts against the same strikes with bid, ask, last and volume, parsed out of
Alpaca's option snapshots (60 s cache, 10 pages of 50 max).

The loop also **trades** long options. When an idea's holding period fits 7–45
days the strategy marks it `instrument="option"`, the selector picks a contract
inside the premium, spread and open-interest caps — at the expiry nearest the
idea's holding period (a 30-day thesis buys a contract that outlives the 30
days, not the front week, and falls back to the nearest shorter one only when
nothing further out quotes and fits) — the risk gate approves it in
whole contracts, and the position manager owns every exit in-loop: a −50%
premium stop and a +1R bank (a 50% gain on the debit) are checked on each
cycle, nothing rests at the venue, and a contract is closed at least two days
before expiry. A dedicated **exit tick** (`EXIT_INTERVAL_MINUTES`, default 1)
re-marks the book every minute, so the premium is read far more often than
the 15-minute loop cycle while the entry search stays where it is.
An option idea is also picked in **its own lane**: it wins the cycle on whether
a contract exists inside its own premium budget and the selector's caps, not on
the confidence of the share trade it would otherwise be ranked against. That
matters because confidence is the gate's score for a share trade, and the rule
that wins this tape is a 5-day RSI reversal, which never asks for a contract —
ranked on that number alone every idea that did ask for one was the runner-up
and the option path stayed dark. An idea whose chain offers nothing falls back
to its underlying, and the rationale says which lane decided.
`OPTIONS_ENABLED` and `RiskLimits.options_enabled` both gate it. The money caps
are settings as well: `OPTIONS_MAX_PREMIUM_PCT` (default 0.02 — the debit at
risk on one idea) and `OPTIONS_MAX_EXPOSURE_PCT` (default 0.10 — total premium
the book may carry) feed `RiskLimits` in both the risk gate and the manual-order
gate. They matter because the budget is a *share of NAV*: 2% of a $900 account
is $18, which is under the price of every listed contract in the watchlist, so
a small book needs the cap raised (or more cash) before the sleeve can trade
anything.

## Quick start

```bash
cd neza
make install     # creates backend/.venv + installs python deps + npm install
make dev         # backend on :8000, frontend on :5173
```

`make dev` runs both in the foreground. To leave them running after the shell
closes (or after an agent session ends), use the detached launcher:

```bash
make serve       # start both in their own session; logs in .logs/
make status      # what is listening, and whether it is actually answering
make stop
```

Open http://localhost:5173 — the dark terminal shell loads with mock data
(top-bar ticker chips, live wire, session indicators) streamed over WebSocket.

Backend API docs live at http://127.0.0.1:8000/docs.

Both dev servers bind a wildcard address, so the documented URLs and the LAN
address all answer: Vite on `::` (Node makes that dual-stack) and uvicorn on
`0.0.0.0`. Not `--host ::` for uvicorn — it leaves `IPV6_V6ONLY` at the macOS
default, so it answers on `::1` and refuses IPv4, which is both Vite's proxy
target (`http://127.0.0.1:8000`) and the address a phone dials. Set
`server.host` in `frontend/vite.config.ts` to `127.0.0.1` if you want loopback
only.

### From your phone

Phones do not survive the dev server. iOS Safari allows six connections per
host; Vite in dev mode needs ~66 unbundled module requests plus a proxied
WebSocket upgrade, so `/ws` never gets to stay open and the header reads
**OFFLINE** while the page itself renders. The browser's HTTP view of the API
still works, which is what makes it look like a server fault.

The backend serves the built dashboard itself, so the phone gets HTML, `/api`
and `/ws` from one origin with no proxy in the path:

```bash
make app                 # build frontend/dist, then serve it from :8000
# or, when the backend is supervised (it picks up dist/ on restart):
(cd frontend && npm run build) && make supervise
```

Then open `http://<mac-ip>:8000` on the phone (System Settings → Network for
the address; it is the same host:port Vite proxies to). In Safari rather than an
in-app browser, and note plain HTTP is a non-secure context: the wake lock in
`lib/wakeLock.ts` cannot engage, so expect the stream to stop when the screen
locks — HTTPS (Caddy, or `tailscale serve`) is what fixes that.

### Locking it down (the API token)

Serving `/api` from the same origin as the page is what made the phone work, and
it also puts `POST /api/broker/orders`, the live-trading toggle and the kill
switch in reach of everything else on that Wi-Fi. The bind address was never the
access control — a shared token is.

```bash
make token        # mints API_TOKEN into neza/.env and prints it
make supervise    # or re-run `make app` — the API reads it at startup
```

Open the dashboard, paste the token into the lock screen, and that device
remembers it (localStorage). Underneath, the page sends
`Authorization: Bearer <token>` on every fetch and `?token=<token>` on the
WebSocket upgrade — a browser cannot set a header on a socket, so that one
connection carries the token in the URL.

- Only `/`, the built bundle and `/api/system/health` answer without a token: the
  lock screen has to load in order to ask for one, and the launchd agent polls
  health to decide the server is up. `/docs` and the OpenAPI schema stay public
  too — the route list, no data, and a schema you cannot call is not much use.
- An unknown `/api/*` path is refused with 401 rather than 404, so the guard
  cannot be used to discover which routes exist.
- `make token-rotate` replaces the token; every device is asked again, and the
  API has to be restarted to read the new value.
- With `API_TOKEN` empty the API is as open as it was before, and the startup
  log prints a WARNING saying so. Nothing is silently unauthenticated.
- This is a shared secret over plain HTTP, so it stops the casual case — a guest
  on your Wi-Fi, a laptop that finds the port — not a network you do not trust.
  Anything that can sniff the packets can read the token; HTTPS (Caddy,
  `tailscale serve`) is the next layer.

### Keep it running (supervised)

`make serve` detaches from the shell, but it does not survive a reboot, a crash,
or a lid close. The trading loop re-arms the equity stops — `day` orders that
expire at every close — and it can only do that while it is alive, so "running"
has to mean running until you stop it. Hand both processes to launchd:

```bash
make supervise          # install + start both agents (idempotent; re-run after config changes)
make supervisor-status   # launchd state *and* whether the port answers
make unsupervise         # stop and remove the agents
```

- Starts at login, restarts within a few seconds of a crash (`KeepAlive` +
  `ThrottleInterval 30`, so a hard crash-loop does not spin).
- `make stop` is **not** how you stop a supervised server: it kills the process
  and launchd brings it back. Use `make unsupervise` (or `launchctl bootout`).
- The loop's 15-minute phase starts at process start, so a restart shifts the
  tick times rather than preserving them.
- The backend runs **without `--reload`**: a supervised process must not restart
  mid-cycle because a file changed. Edit code, then `make supervise` again.
- The backend binds `0.0.0.0:8000` and serves the built dashboard, which is what
  lets a phone on the LAN open `http://<mac-ip>:8000` with `/api` and `/ws` on
  the same origin (see *From your phone*). It can place orders and flip the
  live-trading flag, so that address is reachable from your network — as it
  already was through Vite's proxy on :5173. Set `API_TOKEN` (`make token`) to
  put it behind the lock screen; see *Locking it down*. Uses
  `http://127.0.0.1:8000/docs`, not `localhost:8000`.
- Logs: `.logs/backend.supervisor.log` / `.err.log`, `.logs/vite.supervisor.*`.
- Plists are rendered from this checkout (absolute paths) into
  `~/Library/LaunchAgents/`; nothing about your home directory is committed.
- Agents start at **login**, not at boot. Pre-login start needs a root
  LaunchDaemon, which is not what this does.
- **The checkout must not sit in a TCC-protected folder.** macOS refuses to exec
  a LaunchAgent's program from `~/Documents`, `~/Desktop` or `~/Downloads`:
  launchd reports `exit 78: EX_CONFIG` and prints nothing to the job's own logs,
  so `make supervisor-status` is where the diagnosis shows up (it names this
  cause). `make serve` is unaffected — it inherits your terminal's permissions —
  but it does not survive a reboot. Move the checkout to e.g. `~/code/neza` to
  supervise.

Both launchers refuse to start on a port something else holds, and
`make status` / `make supervisor-status` report a port served by more than one
server — two backends on one port means two schedulers trading one account. A
uvicorn reloader and its worker hold the socket together and count as one.

## Configuration

Copy `.env.example` to `.env` and fill in keys as you add data providers.
Keys are read once in `backend/app/config.py`; nothing is hardcoded.

## Phases

- [x] **Phase 0** — folder structure + naming (product: **Neza**)
- [x] **Phase 1** — FastAPI skeleton + React dark-terminal shell (mock data)
- [x] Phase 2 — MKTS screen with real data (yfinance + FRED)
- [x] Phase 3 — Backtesting engine + BTST screen
- [x] Phase 4 — PORT screen (VaR, attribution, stress tests)
- [x] Phase 5 — Agent framework + deterministic RiskAgent + unit tests
- [x] Phase 6 — MarketAnalystAgent + StrategyAgent + backtest gate
- [x] Phase 7 — DecisionAgent + ExecutionAgent + Alpaca paper trading
- [x] Phase 8 — AGENTS dashboard + kill switch + alerts
- [x] Phase 9 — NODE graph editor wired to data, signals, orders
- [x] Phase 10 — nightly/weekly self-improvement jobs + IBKR adapter

## Safety invariants

1. Default mode is **PAPER**. `LIVE` requires `ENABLE_LIVE=true` **and**
   `TRADING_MODE=LIVE`; the live-trading toggle refuses to enable otherwise, and
   startup re-checks the persisted flag against the environment. The credential
   check fails closed too — paper keys get a 401 from the live host, so check
   readiness with `make preflight` rather than assuming.
2. The kill switch (dashboard button + API + file flag) cancels open orders and
   flattens positions immediately.
3. Every order and trade, and every agent decision, is logged to SQLite with a
   full audit trail.
4. Position sizing, risk checks, and order placement are deterministic Python —
   never LLM output.