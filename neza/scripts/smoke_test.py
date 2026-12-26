#!/usr/bin/env python3
"""Smoke-test the Neza backend: REST endpoints + WebSocket handshake.

Run the backend first, then this script:

    cd neza/backend
    .venv/bin/uvicorn app.main:app --port 8000 &

    .venv/bin/python ../scripts/smoke_test.py --wait

Pass `--wait` to poll until the server is reachable. Assertions are shape-based
so the suite passes whether market data comes from the live providers or the
deterministic fallback.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

# The assertions below compare shapes against the enums they come from rather
# than against a written-down count. Reading them needs the app importable, so
# the backend directory is put on the path — the script is run from the venv
# that serves it, whatever the working directory is.
_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.config import get_settings  # noqa: E402 — after the path is set
from app.schemas.agent import AgentRole  # noqa: E402 — after the path is set

BASE = "http://127.0.0.1:8000"

# The API asks for a token whenever API_TOKEN is set, which it must be as soon
# as the server is reachable from the phone. Read from the same .env the server
# reads, so one setting covers both; empty leaves these calls unauthenticated.
_TOKEN = get_settings().api_token.strip()
AUTH = {"Authorization": f"Bearer {_TOKEN}"} if _TOKEN else {}


def get(path: str) -> dict:
    req = urllib.request.Request(BASE + path, headers=AUTH)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={**AUTH, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


async def check_ws() -> None:
    import websockets

    # A WebSocket handshake cannot carry a header, so the token rides in the
    # query string — the same form the dashboard's own socket uses.
    url = "ws://127.0.0.1:8000/ws" + (f"?token={quote(_TOKEN)}" if _TOKEN else "")
    async with websockets.connect(url) as ws:
        hello = json.loads(await ws.recv())
        assert hello.get("type") == "hello", hello
        assert hello.get("app") == "Neza", hello
        print("ws hello:", hello.get("type"), "|", hello.get("app"))

        await ws.send(json.dumps({"type": "ping", "t": 42}))
        seen_tick = False
        for _ in range(5):
            msg = json.loads(await ws.recv())
            if msg.get("type") == "tick":
                seen_tick = True
                data = msg.get("data", {})
                chips = data.get("chips", [])
                assert len(chips) >= 6, chips
                # Crypto rides the same chip payload and ticks outside US hours.
                symbols = [c["symbol"] for c in chips]
                assert "BTC/USD" in symbols, symbols
                # The broker book rides along on the same stream.
                if "account" in data:
                    assert "equity" in data["account"], data["account"]
                    assert "positions" in data, data
                print("ws tick: chips =", [c["symbol"] for c in chips])
        assert seen_tick, "no tick received"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", action="store_true", help="poll for the server before testing")
    args = parser.parse_args()

    if args.wait:
        for _ in range(60):
            try:
                get("/api/system/health")
                break
            except Exception:
                time.sleep(0.5)
        else:
            print("backend did not come up", file=sys.stderr)
            sys.exit(1)

    meta = get("/api/system/meta")
    assert meta["app_name"] == "Neza", meta
    print("meta:", meta)

    print("health:", get("/api/system/health"))

    chips = get("/api/markets/ticker-chips")["chips"]
    # Equities plus the crypto pairs that keep the tape moving after hours.
    assert len(chips) >= 6, chips
    assert any("/" in c["symbol"] for c in chips), chips
    print("chips:", {c["symbol"]: c["change_pct"] for c in chips})

    news = get("/api/markets/news-wire")["items"]
    assert len(news) > 0, news
    print("news items:", len(news))

    sessions = get("/api/system/sessions")["sessions"]
    print("sessions:", {s["market"]: s["is_open"] for s in sessions})

    overview = get("/api/markets/overview?timeframe=1D")
    assert len(overview["heatmap"]) == 8, overview["heatmap"]
    assert len(overview["indices"]) == 11, overview["indices"]
    assert len(overview["fx"]) == 12, overview["fx"]
    assert len(overview["commodities"]) == 12, overview["commodities"]
    assert len(overview["crypto"]) == 8, overview["crypto"]
    assert 0 <= overview["pulse"]["score"] <= 100
    assert len(overview["pulse"]["sparkline"]) > 0
    print("overview:", overview["source"], "| pulse =", overview["pulse"]["score"], overview["pulse"]["regime"])

    sovereign = get("/api/markets/sovereign")
    assert len(sovereign["curve"]) >= 4, sovereign["curve"]
    print("sovereign curve:", [(p["tenor"], p["yield_pct"]) for p in sovereign["curve"]])

    macro = get("/api/markets/macro")
    assert len(macro["series"]) == 6, macro["series"]
    print("macro series:", [(m["series_id"], m["available"]) for m in macro["series"]])

    strategies_resp = get("/api/backtest/strategies")
    assert len(strategies_resp["strategies"]) >= 4, strategies_resp
    print("strategies:", [s["id"] for s in strategies_resp["strategies"]])

    run = post("/api/backtest/run", {"strategy": "momentum_12_1", "symbol": "SPY", "days": 300})
    assert len(run["series"]["equity"]) == 300, run["series"]
    assert run["metrics"]["final_equity"] > 0
    print("backtest run: sharpe", run["metrics"]["sharpe"], "| maxDD", run["metrics"]["max_drawdown"])

    opt = post("/api/backtest/optimize", {"strategy": "momentum_n", "symbol": "SPY", "days": 300})
    assert opt["n_trials"] == 4, opt
    assert len(opt["sweep"]) == 4, opt
    assert 0.0 <= opt["pbo"] <= 1.0
    print("optimize:", opt["best_params"], "| pbo", opt["pbo"], "| dsr", opt["deflated_sharpe"])

    vol = get("/api/backtest/vol-surface?symbol=SPY&days=300")
    assert len(vol["surface"]) == len(vol["tenors_days"])
    assert len(vol["surface"][0]) == len(vol["moneyness"])
    print("vol surface: atm", vol["atm_vol"], "| tenors", vol["tenors_days"])

    port = get("/api/portfolio/overview")
    assert port["summary"]["nav"] == 1_000_000.0
    assert len(port["sleeves"]) == 4
    assert len(port["attribution"]) == 9
    assert len(port["var"]["methods"]) == 6
    assert len(port["stress"]) == 4
    print("portfolio:", port["summary"]["net_exposure_pct"], "| zone", port["summary"]["risk_zone"], "| kupiec p", port["var"]["kupiec"]["p_value"])

    # Run the agent loop under the kill switch: the endpoint and the halt path
    # get exercised, but no order can reach the broker. Now that a crypto
    # strategy can pass the gate, an unguarded run would spend real paper money
    # from a smoke test — which is exactly what a smoke test must never do.
    armed = post("/api/agents/kill-switch?flatten=false", {})
    assert armed["active"] is True, armed
    loop = post("/api/agents/run", {})
    assert loop["status"] == "halted", loop["status"]
    print("agents loop (kill switch armed):", loop["status"])
    assert post("/api/agents/kill-switch/reset", {})["active"] is False

    trades = get("/api/agents/recent-trades")
    print("recent trades in DB:", len(trades["trades"]))

    dash = get("/api/agents/dashboard")
    assert dash["mode"] == "PAPER"
    # One card per role, checked against the enum rather than a literal: the
    # dashboard gained the position manager (a 7th) and this line still said 6,
    # so the smoke test failed here and never reached the checks below it.
    roles = {agent["role"] for agent in dash["agents"]}
    assert roles == {role.value for role in AgentRole}, roles
    assert len(dash["log"]) > 0
    print("agents dashboard: mode", dash["mode"], "| kill", dash["kill_switch"], "| agents", len(dash["agents"]), "| log", len(dash["log"]))

    armed = post("/api/agents/kill-switch?flatten=false", {})
    assert armed["active"] is True
    # Must not touch the broker: flattening liquidates the paper account.
    assert armed["cancelled_orders"] == 0, armed
    assert armed["flattened_positions"] == 0, armed
    assert get("/api/agents/dashboard")["kill_switch"] is True
    reset = post("/api/agents/kill-switch/reset", {})
    assert reset["active"] is False
    print("kill switch:", armed["active"], "->", reset["active"])

    # --- broker book: strictly read-only ------------------------------------
    # Nothing here may place, amend or cancel an order. The account is the
    # user's, and an earlier flatten-based smoke test emptied it.
    account = get("/api/broker/account")
    assert account["connected"] is True, account
    assert account["broker"] in {"alpaca", "paper"}, account
    positions = get("/api/broker/positions")
    orders = get("/api/broker/orders?limit=10")
    for pos in positions:
        assert pos["price_source"] in {"live", "broker"}, pos
        assert pos["last_price"] > 0, pos
    print(
        "broker book:",
        f"equity ${account['equity']:,.2f}",
        f"| cash ${account['cash']:,.2f}",
        f"| positions {len(positions)}",
        f"| orders {len(orders)}",
        f"| equity source {account['source']}",
    )

    # --- manual order gate: only the paths that cannot send an order --------
    # A blocked order must never reach the broker, which is why this assertion
    # is safe to run against the real paper account.
    blocked = post(
        "/api/broker/orders",
        {"symbol": "NVDA", "side": "sell", "quantity": 999, "override": True},
    )
    assert blocked["status"] == "blocked", blocked
    assert blocked["fill"] is None, blocked
    print("order gate: blocked ->", blocked["blockers"][0])

    lib = get("/api/nodes/library")
    assert len(lib["library"]) == 6
    graph = {
        "symbol": "KO",
        "nodes": [
            {"id": "n1", "type": "market_data", "params": {"symbol": "KO"}, "position": {}},
            {"id": "n2", "type": "indicator", "params": {"kind": "momentum", "window": 63}, "position": {}},
            {"id": "n3", "type": "python_code", "params": {"expression": "value > 0"}, "position": {}},
            {"id": "n4", "type": "stage_order", "params": {"size_pct": 0.05}, "position": {}},
        ],
        "edges": [{"source": "n1", "target": "n2"}, {"source": "n2", "target": "n3"}, {"source": "n3", "target": "n4"}],
    }
    ex = post("/api/nodes/execute", graph)
    assert ex["error"] is None and len(ex["results"]) == 4
    assert ex["ticket"] is not None
    print("nodes execute:", ex["ticket"]["side"], ex["ticket"]["symbol"], "|", ex["summary"])

    nightly = post("/api/system/jobs/nightly", {})
    assert len(nightly["reviewed"]) >= 4
    weekly = post("/api/system/jobs/weekly", {})
    assert len(weekly["proposals"]) >= 8
    print("self-improvement: nightly", len(nightly["reviewed"]), "strategies | weekly", weekly["note"])

    asyncio.run(check_ws())
    print("SMOKE TEST OK")


if __name__ == "__main__":
    main()