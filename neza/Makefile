.PHONY: install backend frontend app dev serve stop status test preflight supervise supervisor-status unsupervise

PY ?= python3.11

install:
	@./scripts/bootstrap.sh

# Run the FastAPI server (auto-reload) on :8000.
# `--host 0.0.0.0`, not uvicorn's default 127.0.0.1 and not `::`: on macOS
# uvicorn leaves IPV6_V6ONLY set, so `::` answers on ::1 only and refuses the
# IPv4 that Vite's proxy (http://127.0.0.1:8000) and a phone on the LAN use.
backend:
	@cd backend && .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Run the Vite dev server on :5173
frontend:
	@cd frontend && npm run dev

# Build the dashboard and serve it from the API itself on :8000 — one origin,
# one process, no proxy. Use this from a phone: the dev server's ~66 module
# requests plus a proxied WebSocket upgrade exceed what iOS Safari will hold
# open, which leaves the phone on OFFLINE while the page still renders.
app:
	@cd frontend && npm run build
	@cd backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# Run both. Backend is backgrounded; Ctrl-C stops the frontend and backend.
dev:
	@trap 'kill 0' INT TERM EXIT; \
	(cd backend && .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000) & \
	cd frontend && npm run dev

# Run both in the background, detached from this shell (survives the terminal).
# Logs: .logs/backend.log, .logs/vite.log
serve:
	@python3 scripts/dev_servers.py

# Is this install ready to trade real money? Read-only: asks both Alpaca hosts
# which one accepts the configured keys, then lists what still blocks live
# trading. Places no orders and prints no secrets.
preflight:
	@cd backend && .venv/bin/python ../scripts/preflight_live.py

# Supervise both servers with launchd: start at login, restart on crash, survive
# the terminal. Use this instead of `serve` for anything that must stay up — the
# loop re-arms the equity stops (`day` orders) every session, and it can only do
# that while it is alive. Idempotent: re-run after changing the config.
supervise:
	@python3 scripts/install_supervisor.py

# Is launchd actually running them? Checks the job state *and* the port, because
# "loaded" and "answering" are different claims.
supervisor-status:
	@python3 scripts/install_supervisor.py --status

# Stop supervising and remove the agents. Leaves the database untouched.
unsupervise:
	@python3 scripts/install_supervisor.py --uninstall

stop:
	@python3 scripts/dev_servers.py --stop
	@echo "note: launchd-supervised servers restart seconds after being killed —"
	@echo "      use 'make unsupervise' if 'make supervise' installed them."

status:
	@python3 scripts/dev_servers.py --status

test:
	@cd backend && .venv/bin/pytest