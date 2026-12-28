.PHONY: install backend frontend app dev serve stop status test preflight token token-rotate supervise supervisor-status unsupervise qlib-venv

PY ?= python3.11

install:
	@./scripts/bootstrap.sh

# Run the FastAPI server (auto-reload) on :8000.
# `--host 0.0.0.0`, not uvicorn's default 127.0.0.1 and not `::`: on macOS
# uvicorn leaves IPV6_V6ONLY set, so `::` answers on ::1 only and refuses the
# IPv4 that Vite's proxy (http://127.0.0.1:8000) and a phone on the LAN use.
backend:
	@cd backend && .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Build the virtualenv Microsoft qlib trains in. Deliberately separate from
# backend/.venv: qlib drags in jupyter, mlflow, gym and cvxpy versions that
# fight the API's pins, so the API never imports it — it shells out to
# scripts/qlib_model.py with this interpreter (`app/services/qlib_model`).
# Only the research-only Model tab needs it; nothing it ranks is ever traded.
qlib-venv:
	@$(PY) -m venv backend/.venv-qlib
	@backend/.venv-qlib/bin/python -m pip install --quiet --upgrade pip setuptools wheel setuptools_scm
	@backend/.venv-qlib/bin/python -m pip install --quiet "pyqlib==0.9.7" lightgbm
	@backend/.venv-qlib/bin/python -c "import qlib, lightgbm; print('qlib', qlib.__version__, '· lightgbm', lightgbm.__version__)"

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

# Print the token /api and /ws require, minting one into neza/.env if there is
# none. Paste it into the dashboard's lock screen on each device. The API is
# reachable from the whole Wi-Fi (`make app` / `make supervise` bind 0.0.0.0),
# so this is what keeps the order-placing routes to yourself.
token:
	@python3 scripts/set_api_token.py

# Replace it. Every unlocked device is signed out and asks again; the API has to
# be restarted (`make supervise`, or re-run `make app`) to read the new value.
token-rotate:
	@python3 scripts/set_api_token.py --rotate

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