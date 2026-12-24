.PHONY: install backend frontend dev serve stop status test preflight supervise supervisor-status unsupervise

PY ?= python3.11

install:
	@./scripts/bootstrap.sh

# Run the FastAPI server (auto-reload) on :8000.
# `--host ::` binds dual-stack so http://localhost:8000 and http://127.0.0.1:8000
# both work; uvicorn's default 127.0.0.1 is IPv4-only and fails on macOS, where
# `localhost` resolves to ::1 first.
backend:
	@cd backend && .venv/bin/uvicorn app.main:app --reload --host :: --port 8000

# Run the Vite dev server on :5173
frontend:
	@cd frontend && npm run dev

# Run both. Backend is backgrounded; Ctrl-C stops the frontend and backend.
dev:
	@trap 'kill 0' INT TERM EXIT; \
	(cd backend && .venv/bin/uvicorn app.main:app --reload --host :: --port 8000) & \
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