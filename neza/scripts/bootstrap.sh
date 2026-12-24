#!/usr/bin/env bash
# Bootstrap Neza: create the backend virtualenv, install Python deps, then
# install frontend deps. Idempotent — safe to re-run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3.11}"

echo "[neza] bootstrapping backend (python: $PY) ..."
cd "$ROOT/backend"
if [ ! -d ".venv" ]; then
  "$PY" -m venv .venv
fi
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt

echo "[neza] bootstrapping frontend ..."
cd "$ROOT/frontend"
npm install

echo "[neza] done. Start the app with: make dev"