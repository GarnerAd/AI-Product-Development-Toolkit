#!/usr/bin/env python3
"""Verify that Neza can trade real money, without placing anything.

Answers the one question the dashboard cannot: are the configured Alpaca keys
*live* keys? Paper keys answer 401 on `api.alpaca.markets`, so asking both hosts
is the only honest test — and it is a read (`GET /v2/account`), so running this
cannot move money. The secret is never printed, only a fingerprint of the key.

    cd neza/backend
    .venv/bin/python ../scripts/preflight_live.py

Exit 0 when the live account answers, the environment authorises live trading,
and the kill switch is clear. Anything else prints the exact list to fix.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.services.control import is_kill_switch_active  # noqa: E402
from app.services.live_guard import live_blockers  # noqa: E402

HOSTS = {"paper": "https://paper-api.alpaca.markets", "live": "https://api.alpaca.markets"}


def _account(env: str, key: str, secret: str) -> tuple[int, dict]:
    try:
        resp = httpx.get(
            f"{HOSTS[env]}/v2/account",
            headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
            timeout=20.0,
        )
    except httpx.HTTPError as exc:
        return 0, {"message": f"unreachable: {exc}"}
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"message": resp.text[:120]}


def _money(value) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _track_record() -> str:
    """What the paper account has actually done, as a fact rather than a claim.

    The README used to advertise a minimum-paper-days gate before live trading.
    No such gate was ever implemented, so this reports the record instead: an
    operator deciding to risk real money should see how much paper evidence
    stands behind the strategy.
    """
    from app.db import get_session
    from app.db.models import Trade

    session = get_session()
    try:
        rows = session.query(Trade).all()
    finally:
        session.close()
    stamps = sorted(row.ts for row in rows if row.ts)
    if not stamps:
        return "no trades recorded yet"
    days = sorted({stamp.date() for stamp in stamps})
    span = f"{days[0]} → {days[-1]}" if len(days) > 1 else str(days[0])
    return (
        f"{len(rows)} trades over {len(days)} day(s) ({span}), "
        f"last {stamps[-1]:%Y-%m-%d %H:%MZ}"
    )


def _fingerprint(pair: tuple[str, str]) -> str:
    key = pair[0]
    return f"{key[:4]}...{key[-2:]}" if key else "MISSING"


def main() -> int:
    settings = get_settings()

    print("Neza · live-trading preflight")
    print("=" * 66)
    print(f"paper keys {_fingerprint(settings.alpaca_keys(live=False))}")
    print(f"live keys  {_fingerprint(settings.alpaca_keys(live=True))}")
    print(f"mode       TRADING_MODE={settings.trading_mode}  ENABLE_LIVE={settings.enable_live}")
    print(f"           ALPACA_PAPER={settings.alpaca_paper} (the runtime switch picks the host)")

    print("\nCredentials  (read-only GET /v2/account)")
    reachable: dict[str, bool] = {}
    for env in ("paper", "live"):
        # Each host is asked with its own pair: Alpaca keys are per-venue, so a
        # 401 on the venue the bot is not pointing at is expected, not a fault.
        status, body = _account(env, *settings.alpaca_keys(live=(env == "live")))
        reachable[env] = status == 200
        if status == 200:
            print(f"  {env:<5} 200  account {body.get('account_number')} · {body.get('status')}")
            print(
                f"        equity {_money(body.get('equity'))} · buying power "
                f"{_money(body.get('buying_power'))} · crypto {body.get('crypto_status')}"
            )
        else:
            print(f"  {env:<5} {status or 'ERR'}  {str(body.get('message'))[:90]}")

    print("\nAuthorisation")
    blockers = live_blockers(settings)
    for reason in blockers:
        print(f"  BLOCKED  {reason}")
    if not blockers:
        print("  ok       environment authorises live trading")

    print("\nKill switch")
    try:
        active = is_kill_switch_active()
    except Exception as exc:  # noqa: BLE001 - a missing DB is not a live-readiness signal
        active = None
        print(f"  skipped  could not read the flag ({exc})")
    if active is True:
        print("  BLOCKED  kill switch is active — clear it before going live")
    elif active is False:
        print("  ok       clear")

    print("\nHistory")
    try:
        print(f"  paper    {_track_record()}")
        print("           (counts, not P&L — pair the fills before trusting a win rate)")
    except Exception as exc:  # noqa: BLE001 - a missing ledger must not block the verdict
        print(f"  skipped  could not read the ledger ({exc})")

    ready = reachable["live"] and not blockers and active is False
    print("\n" + "=" * 66)
    if ready:
        print("READY — live trading is reachable and authorised.")
        print("Enable it:  POST /api/system/live-trading/toggle {\"confirm\": true, \"enabled\": true}")
        return 0

    print("NOT READY.")
    if not reachable["live"]:
        print("  · The live host rejected these keys. Live keys come from a funded live")
        print("    Alpaca account (Dashboard → API Keys, with the account in Live mode).")
    if blockers:
        print("  · Set in neza/.env, then restart: " + "; ".join(blockers))
    if active is True:
        print("  · Release the kill switch: POST /api/agents/kill-switch/reset")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
