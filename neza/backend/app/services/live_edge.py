"""The live tape's verdict: the R multiple each strategy actually realised.

The nightly review scores a rule on years of history, and a rule can be right
about history and wrong about this month. Nothing noticed: the trade log was
written by the manager and read only by the dashboard, so a strategy could lose
money on every trade it took and still be re-scored every night as healthy.

This closes the loop from the realised end. The trade log is replayed the way
`portfolio.trade_pl` replays fills — oldest first, FIFO — so each matched
portion of a sell is one round trip, attributed to the strategy that opened the
lot and measured in R: the move from entry to exit divided by the stop distance
that was set at entry. R is the unit the exit ladder is already written in (the
target is 2.5R, the trail gives back from 1.5R), so a round trip is comparable
across symbols and volatility instead of across price levels.

Twenty round trips is the floor before the tape may say anything, and it
disagrees only when the optimistic end of the mean's error bar is still below
zero: one bad week is noise, not a verdict. When it does disagree the nightly
review counts the night as a failure exactly as it counts a gate failure, so a
rule the market has stopped paying is switched off the way a rule that never
passed the gate is.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from .protection import bare_symbol

# Round trips a strategy needs before its live record may say anything. Twenty
# is a few weeks of the basket rules and about a month of a single-name one;
# below it the mean R is an anecdote dressed as a measurement.
MIN_ROUND_TRIPS = 20

UNATTRIBUTED = "unattributed"

_EPS = 1e-9
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _as_utc(value) -> datetime | None:
    """Normalise a naive/aware column or ISO string to an aware UTC instant."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def _r_multiple(entry: float, exit_price: float, stop: float | None) -> float | None:
    """R realised on a long lot: the move, measured in the risk that was taken.

    A row without a usable stop is left unscored rather than guessed: an
    invented denominator is an invented verdict.
    """
    if stop is None or entry <= 0 or stop <= 0 or stop >= entry:
        return None
    return (exit_price - entry) / (entry - stop)


def _fill(row) -> dict | None:
    """One `trades` row as a fill, or None when it cannot be replayed."""
    side = str(getattr(row, "side", "") or "").lower()
    quantity = float(getattr(row, "quantity", 0.0) or 0.0)
    price = float(getattr(row, "price", 0.0) or 0.0)
    if side not in ("buy", "sell") or quantity <= 0 or price <= 0:
        return None
    stop = getattr(row, "stop_loss", None)
    return {
        "ts": _as_utc(getattr(row, "ts", None)),
        "symbol": bare_symbol(str(getattr(row, "symbol", "") or "")),
        "side": side,
        "quantity": quantity,
        "price": price,
        "stop": float(stop) if stop else None,
        "strategy": getattr(row, "strategy", None),
    }


def round_trips(rows) -> list[dict]:
    """Replay the trade log oldest-first, matching each sell to its cost lots.

    `rows` are `trades` rows (or anything with the same attributes). A buy opens
    a lot that remembers the strategy that opened it and the stop it carried; a
    sell draws on the oldest lots, and every matched portion is one round trip
    — its own strategy, its own entry, its own R. `strategy` on a sell row is
    the exit reason (`protective_stop`, `target`, `trail`, …), kept as
    `exit_reason` so the scorecard can say which rung of the ladder earned it.

    A sell with no lot to draw on (a short, or a buy older than the log) is
    skipped rather than paired with an invented cost basis.
    """
    fills = [fill for fill in (_fill(row) for row in rows) if fill is not None]
    fills.sort(key=lambda fill: (fill["ts"] or _EPOCH, 0 if fill["side"] == "buy" else 1))

    lots: dict[str, list[dict]] = {}
    trips: list[dict] = []
    for fill in fills:
        stack = lots.setdefault(fill["symbol"], [])
        if fill["side"] == "buy":
            stack.append(
                {
                    "quantity": fill["quantity"],
                    "price": fill["price"],
                    "stop": fill["stop"],
                    "strategy": fill["strategy"] or UNATTRIBUTED,
                    "ts": fill["ts"],
                }
            )
            continue

        remaining = fill["quantity"]
        while remaining > _EPS and stack:
            lot = stack[0]
            take = min(lot["quantity"], remaining)
            r = _r_multiple(lot["price"], fill["price"], lot["stop"])
            trips.append(
                {
                    "strategy": lot["strategy"],
                    "symbol": fill["symbol"],
                    "opened_at": _iso(lot["ts"]),
                    "closed_at": _iso(fill["ts"]),
                    "quantity": round(take, 8),
                    "entry": round(lot["price"], 6),
                    "exit": round(fill["price"], 6),
                    "stop": lot["stop"],
                    "exit_reason": fill["strategy"] or "unknown",
                    "r": None if r is None else round(r, 3),
                    "holding_days": (
                        round((fill["ts"] - lot["ts"]).total_seconds() / 86400.0, 2)
                        if fill["ts"] and lot["ts"]
                        else None
                    ),
                }
            )
            remaining -= take
            lot["quantity"] -= take
            if lot["quantity"] <= _EPS:
                stack.pop(0)
    return trips


def _verdict(n: int, mean: float | None, se: float | None) -> str:
    """What the tape is allowed to say about a strategy, given its record."""
    if not n or mean is None:
        return "no live record"
    if n < MIN_ROUND_TRIPS:
        return "too few to say"
    band = se or 0.0
    # The whole error bar counts: a mean whose optimistic end is still under
    # zero is the tape disagreeing, not a week that went the wrong way.
    if mean + band < 0:
        return "tape disagrees"
    if mean - band > 0:
        return "tape agrees"
    return "inconclusive"


def by_strategy(trips: list[dict]) -> dict[str, dict]:
    """Per-strategy realised record: how often it paid, and the mean R ± 1 SE."""
    groups: dict[str, list[dict]] = {}
    for trip in trips:
        groups.setdefault(trip["strategy"], []).append(trip)

    out: dict[str, dict] = {}
    for strategy, group in sorted(groups.items()):
        scored = [trip["r"] for trip in group if trip["r"] is not None]
        n = len(scored)
        mean = sum(scored) / n if n else None
        se = None
        if n > 1:
            spread = sum((r - mean) ** 2 for r in scored) / (n - 1)
            se = math.sqrt(spread) / math.sqrt(n)
        wins = sum(1 for r in scored if r > 0)
        exits: dict[str, dict] = {}
        for trip in group:
            bucket = exits.setdefault(trip["exit_reason"], {"n": 0, "sum_r": 0.0, "scored": 0})
            bucket["n"] += 1
            if trip["r"] is not None:
                bucket["sum_r"] += trip["r"]
                bucket["scored"] += 1
        out[strategy] = {
            "strategy": strategy,
            "round_trips": len(group),
            "scored": n,
            "wins": wins,
            "losses": n - wins,
            "win_rate": round(wins / n, 3) if n else None,
            "avg_r": None if mean is None else round(mean, 3),
            "se_r": None if se is None else round(se, 3),
            "total_r": round(sum(scored), 3) if n else None,
            "exits": {
                reason: {
                    "n": bucket["n"],
                    "avg_r": (
                        round(bucket["sum_r"] / bucket["scored"], 3)
                        if bucket["scored"]
                        else None
                    ),
                }
                for reason, bucket in sorted(exits.items())
            },
            "verdict": _verdict(n, mean, se),
        }
    return out


def disagrees(record: dict | None) -> bool:
    """True when a strategy's live record contradicts what it was approved on."""
    return bool(record) and record.get("verdict") == "tape disagrees"


def note(record: dict | None) -> str | None:
    """One line for `StrategyState.note` / the nightly report, or None if empty."""
    if not record or not record.get("round_trips"):
        return None
    trips = record["round_trips"]
    avg, se = record.get("avg_r"), record.get("se_r")
    if avg is None:
        return f"live: {trips} round trips, none with a usable stop"
    band = f"±{se:.2f}" if se is not None else ""
    return f"live: {trips} round trips, mean {avg:+.2f}R{band} — {record['verdict']}"


def trips(session=None) -> list[dict]:
    """Every closed round trip in the trade log, oldest first. Cheap to replay.

    The same replay the scorecard is built from, handed out as rows so the
    bankroll (`services/stake.settle`) can book each trip against its rule.
    """
    from ..db import get_session
    from ..db.models import Trade

    own_session = session is None
    if own_session:
        session = get_session()
    try:
        return round_trips(session.query(Trade).all())
    finally:
        if own_session:
            session.close()


def scorecard(session=None) -> dict:
    """The whole live record, rebuilt from the trade log. Cheap to recompute."""
    trips_ = trips(session)
    strategies = by_strategy(trips_)
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "min_round_trips": MIN_ROUND_TRIPS,
        "round_trips": len(trips_),
        "scored": sum(1 for trip in trips_ if trip["r"] is not None),
        "strategies": {k: v for k, v in strategies.items() if k != UNATTRIBUTED},
        "unattributed": strategies.get(UNATTRIBUTED),
    }
