"""Per-trade profit and loss: what each trade actually made or lost.

The `trades` table only holds what the position manager wrote down (protective
exits); it has no buy side, so it cannot price a trade. The broker's order
history and the manual ledger both carry every side, so this module replays
fills in time order and matches each sell against the oldest open cost lot
(FIFO) — the same rule ``manager._realized`` uses for the running total — and
reports the profit or loss of each closing trade.

Open positions are reported separately as unrealised P&L: they have not made
or lost anything yet, and counting them as realised would overstate the record.
"""
from __future__ import annotations

import datetime as dt
import logging

from .manager import BROKER_KEY, now_iso

logger = logging.getLogger(__name__)

# A fill worth less than a cent is dust — Alpaca leaves ~1e-8 of a coin behind
# when it flattens a position — and its percentage P&L would be pure noise.
DUST_NOTIONAL = 0.01

# How many closed orders the venue returns in one read. Every fill is replayed,
# so this is also the depth of the cost-basis window.
ORDER_LIMIT = 500

_EPS = 1e-12
_EPOCH = dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def _money(value: float) -> float:
    """Round to cents without emitting -0.0 (which renders as "$-0.00")."""
    return round(value, 2) + 0.0


def _as_utc(value: dt.datetime | str | None) -> dt.datetime | None:
    """Normalise a DB-naive datetime or ISO string to an aware UTC instant."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def _sym_key(symbol: str) -> str:
    """Match keys across venues: Alpaca reports crypto positions as "ETHUSD"
    while its orders (and our trade rows) say "ETH/USD"."""
    return (symbol or "").upper().replace("/", "")


def _is_real_fill(fill: dict) -> bool:
    side = (fill.get("side") or "").lower()
    qty = float(fill.get("quantity") or 0.0)
    price = float(fill.get("price") or 0.0)
    if side not in ("buy", "sell") or qty <= 0 or price <= 0:
        return False
    return qty * price >= DUST_NOTIONAL


def _holding_days(
    opened_at: dt.datetime | None, closed_at: dt.datetime | None
) -> float | None:
    if opened_at is None or closed_at is None:
        return None
    return round(max((closed_at - opened_at).total_seconds(), 0.0) / 86400.0, 2)


def fifo_closed(fills: list[dict]) -> tuple[list[dict], dict[str, list[dict]]]:
    """Replay fills oldest-first, matching each sell against the oldest cost lot.

    ``fills`` are ``{ts, symbol, side, quantity, price, order_id}`` dicts in any
    order. Returns ``(closed, leftover)``: one row per sell fill with the profit
    or loss it realised, and the per-symbol lots still open. A sell with no lot
    to draw on (history truncated, or a short) comes back with ``pnl=None`` and
    ``basis_missing=True`` rather than inventing a cost basis.
    """
    ordered = sorted(
        (fill for fill in fills if _is_real_fill(fill)),
        key=lambda fill: (
            fill.get("ts") or _EPOCH,
            0 if str(fill.get("side") or "").lower() == "buy" else 1,
        ),
    )
    lots: dict[str, list[dict]] = {}
    closed: list[dict] = []
    for fill in ordered:
        symbol = str(fill.get("symbol") or "")
        side = str(fill.get("side") or "").lower()
        qty = float(fill["quantity"])
        price = float(fill["price"])
        stack = lots.setdefault(symbol, [])
        if side == "buy":
            stack.append({"quantity": qty, "price": price, "ts": fill.get("ts")})
            continue

        remaining = qty
        matched = 0.0
        cost = 0.0
        opened_at: dt.datetime | None = None
        while remaining > _EPS and stack:
            lot = stack[0]
            take = min(lot["quantity"], remaining)
            cost += take * lot["price"]
            matched += take
            if opened_at is None:
                opened_at = lot["ts"]
            remaining -= take
            lot["quantity"] -= take
            if lot["quantity"] <= _EPS:
                stack.pop(0)

        pnl = matched * price - cost if matched > 0 else None
        closed.append(
            {
                "closed_at": _iso(fill.get("ts")),
                "opened_at": _iso(opened_at),
                "symbol": symbol,
                "quantity": round(qty, 8),
                "matched_quantity": round(matched, 8),
                "entry_price": round(cost / matched, 6) if matched > 0 else None,
                "exit_price": round(price, 6),
                "pnl": _money(pnl) if pnl is not None else None,
                "pnl_pct": _money(pnl / cost * 100.0) if pnl is not None and cost > 0 else None,
                "holding_days": _holding_days(opened_at, fill.get("ts")),
                "order_id": fill.get("order_id"),
                "basis_missing": matched <= 0,
            }
        )
    leftover = {
        symbol: [lot for lot in stack if lot["quantity"] > _EPS]
        for symbol, stack in lots.items()
    }
    return closed, {symbol: stack for symbol, stack in leftover.items() if stack}


def summarize(closed: list[dict], open_rows: list[dict]) -> dict:
    """Totals that split what was won from what was lost, trade by trade."""
    known = [row for row in closed if row.get("pnl") is not None]
    wins = [row for row in known if row["pnl"] > 0]
    losses = [row for row in known if row["pnl"] < 0]
    profit = sum(row["pnl"] for row in wins)
    loss = sum(row["pnl"] for row in losses)
    best = max(known, key=lambda row: row["pnl"]) if known else None
    worst = min(known, key=lambda row: row["pnl"]) if known else None
    return {
        "realized_profit": _money(profit),
        "realized_loss": _money(loss),
        "realized_total": _money(sum(row["pnl"] for row in known)),
        "closed_count": len(known),
        "unmatched_count": len(closed) - len(known),
        "winners": len(wins),
        "losers": len(losses),
        "win_rate": round(len(wins) / len(known), 4) if known else None,
        "avg_win": _money(profit / len(wins)) if wins else None,
        "avg_loss": _money(loss / len(losses)) if losses else None,
        "profit_factor": round(profit / abs(loss), 2) if loss < 0 else None,
        "unrealized_total": _money(sum(row.get("unrealized", 0.0) for row in open_rows)),
        "best_symbol": best["symbol"] if best else None,
        "best_pnl": best["pnl"] if best else None,
        "worst_symbol": worst["symbol"] if worst else None,
        "worst_pnl": worst["pnl"] if worst else None,
    }


def _note(closed: list[dict], fills_used: int, source: str) -> str:
    unmatched = sum(1 for row in closed if row["basis_missing"])
    window = (
        f"the venue's last {ORDER_LIMIT} closed orders"
        if source == "broker"
        else "the transaction ledger"
    )
    if unmatched:
        return (
            f"{unmatched} sell(s) had no matching buy in {window}; their cost basis is unknown "
            "and they are left out of the profit and loss totals."
        )
    return f"FIFO matched across {fills_used} fill(s) from {window}."


def _empty(key: str, source: str, error: str) -> dict:
    return {
        "key": key,
        "source": source,
        "as_of": now_iso(),
        "empty": True,
        "note": None,
        "error": error,
        "fills_used": 0,
        "summary": summarize([], []),
        "closed": [],
        "open": [],
    }


def _fills_from_orders(orders) -> list[dict]:
    """Order rows → FIFO fill dicts (only what actually traded)."""
    fills: list[dict] = []
    for order in orders:
        qty = float(getattr(order, "filled_quantity", 0.0) or 0.0)
        price = getattr(order, "filled_avg_price", None)
        if qty <= 0 or price is None or float(price) <= 0:
            continue
        fills.append(
            {
                "ts": _as_utc(
                    getattr(order, "filled_at", None) or getattr(order, "submitted_at", None)
                ),
                "symbol": getattr(order, "symbol", ""),
                "side": (getattr(order, "side", "") or "").lower(),
                "quantity": qty,
                "price": float(price),
                "order_id": getattr(order, "id", None),
            }
        )
    return fills


def _open_from_positions(positions, leftover: dict[str, list[dict]]) -> list[dict]:
    """Open broker positions — unrealised, marked by the broker/live price."""
    lots_by_key = {_sym_key(symbol): lots for symbol, lots in leftover.items()}
    rows: list[dict] = []
    for position in positions:
        qty = float(getattr(position, "quantity", 0.0) or 0.0)
        if qty == 0:
            continue
        symbol = str(getattr(position, "symbol", ""))
        lots = lots_by_key.get(_sym_key(symbol), [])
        opened = min((lot["ts"] for lot in lots if lot["ts"] is not None), default=None)
        rows.append(
            {
                "symbol": symbol,
                "quantity": round(qty, 6),
                "entry_price": round(float(position.avg_entry_price), 4),
                "last_price": round(float(position.last_price), 4),
                "market_value": _money(float(position.market_value)),
                "unrealized": _money(float(position.unrealized_pl)),
                "unrealized_pct": round(float(position.unrealized_pl_pct), 2),
                "opened_at": _iso(opened),
            }
        )
    rows.sort(key=lambda row: -abs(row["market_value"]))
    return rows


def _open_from_lots(leftover: dict[str, list[dict]]) -> list[dict]:
    """Open manual-ledger lots marked to the latest close (cost when unpriced)."""
    if not leftover:
        return []
    try:
        from ..market_data.bars import daily_closes

        closes = daily_closes(sorted(leftover))
    except Exception:  # noqa: BLE001 — an unpriced lot still has a cost basis
        logger.info("no closes for open lots; marking them at cost")
        closes = {}
    rows: list[dict] = []
    for symbol, lots in leftover.items():
        qty = sum(lot["quantity"] for lot in lots)
        if qty <= _EPS:
            continue
        cost = sum(lot["quantity"] * lot["price"] for lot in lots)
        avg = cost / qty
        series = closes.get(symbol)
        last = float(series.iloc[-1]) if series is not None and len(series) else avg
        opened = min((lot["ts"] for lot in lots if lot["ts"] is not None), default=None)
        rows.append(
            {
                "symbol": symbol,
                "quantity": round(qty, 6),
                "entry_price": round(avg, 4),
                "last_price": round(last, 4),
                "market_value": _money(last * qty),
                "unrealized": _money((last - avg) * qty),
                "unrealized_pct": round((last - avg) / avg * 100.0, 2) if avg > 0 else 0.0,
                "opened_at": _iso(opened),
            }
        )
    rows.sort(key=lambda row: -abs(row["market_value"]))
    return rows


def broker_trade_pl() -> dict:
    """Replay the live broker's filled orders into per-trade realised P&L."""
    from .. import broker_book
    from ...brokers.base import BrokerUnavailable

    try:
        book = broker_book.snapshot()
        orders = broker_book.order_views(status="closed", limit=ORDER_LIMIT)
    except BrokerUnavailable:
        logger.info("broker unavailable; no trade history to replay")
        return _empty(BROKER_KEY, "broker", "broker unavailable")

    fills = _fills_from_orders(orders)
    closed, leftover = fifo_closed(fills)
    # `owned`: a trade whose exit is working is still open — the sell has not
    # filled, so the FIFO lots it is closing are still the account's.
    open_rows = _open_from_positions(book["owned"], leftover)
    return {
        "key": BROKER_KEY,
        "source": "broker",
        "as_of": now_iso(),
        "empty": False,
        "note": _note(closed, len(fills), "broker"),
        "error": None,
        "fills_used": len(fills),
        "summary": summarize(closed, open_rows),
        "closed": list(reversed(closed)),
        "open": open_rows,
    }


def manual_trade_pl(name: str) -> dict:
    """Replay one persisted ledger's transactions into per-trade P&L."""
    from ...db import get_session
    from ...db.models import Portfolio, PortfolioTransaction

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return _empty(name, "manual", "not found")
        transactions = (
            session.query(PortfolioTransaction)
            .filter_by(portfolio_id=row.id)
            .order_by(PortfolioTransaction.ts, PortfolioTransaction.id)
            .all()
        )
        fills = [
            {
                "ts": _as_utc(tx.ts),
                "symbol": tx.symbol,
                "side": (tx.side or "").lower(),
                "quantity": float(tx.quantity or 0.0),
                "price": float(tx.price or 0.0),
                "order_id": None,
            }
            for tx in transactions
        ]
    finally:
        session.close()

    closed, leftover = fifo_closed(fills)
    open_rows = _open_from_lots(leftover)
    return {
        "key": name,
        "source": "manual",
        "as_of": now_iso(),
        "empty": False,
        "note": _note(closed, len(fills), "manual"),
        "error": None,
        "fills_used": len(fills),
        "summary": summarize(closed, open_rows),
        "closed": list(reversed(closed)),
        "open": open_rows,
    }


def trade_pl(key: str | None = None) -> dict:
    """`@broker` → the live account; otherwise a persisted ledger."""
    if key in (None, "", BROKER_KEY):
        return broker_trade_pl()
    return manual_trade_pl(key)


