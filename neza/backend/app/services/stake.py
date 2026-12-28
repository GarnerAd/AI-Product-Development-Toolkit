"""The bankroll each rule lives on, in R.

`live_edge` gave the loop a veto, but a veto is not selection pressure. Nothing
made a rule *earn* the right to bet, nothing made the bet grow when a rule was
right, and a rule that had lost every dollar it was ever given still traded at
full size until five nights had passed. Selection needs a currency and a price.

The currency is R — the stop distance the exit ladder is already written in, so
a round trip in BTC/USD and one in KO are the same unit. Every rule is funded
with a bankroll: `STAKE_START_R` stop-outs and not one more. Every round trip it
closes is debited or credited to that bankroll, and the bankroll decides two
things at once.

*May it still trade?* A rule dies when its bankroll reaches zero — the money it
was handed is gone — or when it goes `PATIENCE_SESSIONS` sessions with a shot at
the market and no winning trip to show for it. A "shot" is a proposal of its
that cleared the gate that session, so the clock counts failures against the
opportunities the rule was actually given rather than the quietness of the tape:
a rule that is never asked to trade does not die of not being asked. Dead means
no capital — the strategy agent refuses it outright — and it stays dead until
the weekly walk-forward accepts it again on bars it never saw, which hands back
`REVIVE_R`, half a bankroll.

*How large may it be?* `stake_r / STAKE_START_R` scales the bet: a rule at half
its bankroll bets half, one that has doubled it bets double
(`MAX_SIZE_FACTOR`), and the tape's own verdict tilts it again through
`live_edge`. Size is the reward, so being right is worth more than surviving.

And a rule that has *doubled* its bankroll — money it made, not money it was
given — pays `SPAWN_COST_R` out of that bankroll to fund a challenger of its own
family: a new rule, with the parent's parameters as its start and a bankroll of
its own to lose. That is the only way a new rule enters the world, and it is
paid for by a rule that paid.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from ..config import get_settings

logger = logging.getLogger(__name__)

# Bankroll a rule is handed. Eight stop-outs: at one R a loss, eight of them and
# the rule is dead, which is a few weeks of a single-name rule and about nine
# trips at the -0.9R the breakout rule was actually running.
STAKE_START_R = 8.0
# Sessions with a shot and no winning trip before a rule is stood down. Five is
# a trading week: a rule that cannot bank one winner in a week of being asked is
# holding capital a challenger could use.
PATIENCE_SESSIONS = 5
# The bankroll's say in the size: 1.0 at the starting stake, floored so a
# nearly-broke rule still takes a real (if small) position, capped at double.
MIN_SIZE_FACTOR = 0.25
MAX_SIZE_FACTOR = 2.0
# The tape's tilt, from `live_edge`: a record that clears its error bar on the
# right side earns a bigger bet, one that disagrees is halved while the nightly
# review counts its way to switching the rule off.
AGREE_BOOST = 1.25
DISAGREE_CUT = 0.5
# The whole factor is capped: a rich rule the tape agrees with bets two and a
# half times a normal position, not five.
MAX_TOTAL_FACTOR = 2.5
# A doubled bankroll buys a challenger: the cost comes out of the parent's own
# bankroll, and the challenger starts with exactly that.
SPAWN_STAKE_R = 16.0
SPAWN_COST_R = 4.0
# What a dead rule gets back when it wins its way back through the gate.
REVIVE_R = 4.0
# Funded rules in the book at once, parents and challengers together: a winning
# rule spawns a challenger, never an ant colony.
MAX_FUNDED = 6


def enforced() -> bool:
    """Whether the pressure is switched on for this deployment.

    A settings switch rather than a constant because this is the one mechanic
    that takes a live rule's money away on its own: an operator who wants the
    old behaviour back gets it without a revert.
    """
    return bool(getattr(get_settings(), "stake_enforce", True))


def _utc(value) -> datetime | None:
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


def open_session():
    """A database session, but only when the app already has a database.

    Everything here is read from the strategy agent's hot path, where a missing
    database is ordinary in a unit test and no reason to create one: `get_session`
    would lazily open the deployment's real SQLite file for a test that only
    wanted a proposal back. The app initialises its engine at startup, so a
    running deployment always has one and nothing here is skipped in production.
    """
    from ..db import base, get_session

    if base._Session is None:
        return None
    return get_session()


def _row(session, name: str):
    """The strategy's state row, created unfunded if it has never been seen."""
    from ..db.models import StrategyState

    row = session.get(StrategyState, name)
    if row is None:
        row = StrategyState(
            name=name,
            enabled=1,
            consecutive_failures=0,
            last_score=None,
            note="",
            updated_at=datetime.now(timezone.utc),
        )
        session.add(row)
    return row


def is_dead(state) -> bool:
    """True when a rule has no capital left: broke, or out of patience."""
    if state is None:
        return False
    if getattr(state, "died_at", None) is not None:
        return True
    stake_r = getattr(state, "stake_r", None)
    if stake_r is not None and float(stake_r) <= 0:
        return True
    return int(getattr(state, "dry_sessions", 0) or 0) >= PATIENCE_SESSIONS


def note(state) -> str:
    """One line on the bankroll for `StrategyState.note` / the nightly report."""
    if state is None or getattr(state, "stake_r", None) is None:
        return ""
    stake_r = float(state.stake_r)
    line = f"bankroll {stake_r:.1f}R of {STAKE_START_R:g}"
    dry = int(getattr(state, "dry_sessions", 0) or 0)
    if is_dead(state):
        return f"{line} — dead"
    if dry:
        return f"{line} · {dry}/{PATIENCE_SESSIONS} dry sessions"
    return line


def settle(session, trips=None, now: datetime | None = None) -> list[dict]:
    """Fold the tape into every bankroll, then put down what has run out.

    `trips` are `live_edge.round_trips` rows. Each strategy's bankroll is
    settled against the trips closed since its own `stake_at`, so a nightly job
    that runs twice folds a trip in once; the dry counter moves only in a
    session where the rule had a shot (`last_shot_at`, written by the strategy
    agent when one of its proposals cleared the gate) and banked no winning
    trip.

    The first time a rule is seen after this shipped it is *funded*, not billed:
    it starts on exactly `STAKE_START_R` and the tape it traded before there was
    a bankroll to lose is not charged to it. The stake is the money the rule is
    handed from here on — every trip it closes from now is settled against it —
    so `stake_at` is set to this instant and the older record is never folded in
    afterwards, however often the settlement runs.
    """
    from ..db.models import StrategyState
    from . import live_edge

    now = now or datetime.now(timezone.utc)
    trips = list(trips or [])
    by_name: dict[str, list[dict]] = {}
    for trip in trips:
        by_name.setdefault(trip.get("strategy"), []).append(trip)
    by_name.pop(live_edge.UNATTRIBUTED, None)

    rows = {row.name: row for row in session.query(StrategyState).all()}
    out: list[dict] = []
    for name in sorted(set(rows) | set(by_name)):
        row = rows.get(name) or _row(session, name)
        mine = by_name.get(name, [])
        seeded = row.stake_at is None
        if seeded:
            # Handed a bankroll, not billed for one: the record a rule ran before
            # there was a stake to lose was never sized by it, so charging it now
            # would kill a rule for trades it was not given the money to take.
            # `stake_at` is this instant, so those trips are never folded in later.
            row.stake_r = STAKE_START_R
            row.dry_sessions = 0
        else:
            start = _utc(row.stake_at)
            fresh = [trip for trip in mine if (_utc(trip.get("closed_at")) or now) > start]
            scored = [trip["r"] for trip in fresh if trip.get("r") is not None]
            current = row.stake_r if row.stake_r is not None else STAKE_START_R
            row.stake_r = round(float(current) + sum(scored), 4)
            won = any(r > 0 for r in scored)
            shot = row.last_shot_at is not None and _utc(row.last_shot_at) > start
            if won:
                row.dry_sessions = 0
            elif shot:
                row.dry_sessions = int(row.dry_sessions or 0) + 1
        row.stake_at = now

        dead = is_dead(row)
        if dead:
            if enforced():
                row.enabled = 0
            if row.died_at is None:
                row.died_at = now
        out.append(
            {
                "strategy": name,
                "stake_r": row.stake_r,
                "dry_sessions": int(row.dry_sessions or 0),
                "dead": dead,
                "seeded": seeded,
                "note": note(row),
            }
        )
    return out



def record_shot(strategy_id: str, now: datetime | None = None) -> None:
    """Note that a rule actually got a shot at the market this cycle.

    Called from the strategy agent the moment one of its proposals clears the
    gate. It swallows its own failures: an unwritable audit row must never stop
    a trade from being proposed.
    """
    try:
        session = open_session()
        if session is None:
            return
        try:
            row = _row(session, strategy_id)
            row.last_shot_at = now or datetime.now(timezone.utc)
            session.commit()
        finally:
            session.close()
    except Exception:  # noqa: BLE001 — the dry clock is bookkeeping, not the trade
        logger.warning("could not record a shot for %s", strategy_id, exc_info=True)


def revive(state, now: datetime | None = None) -> bool:
    """Half a bankroll back, for a dead rule the walk-forward accepts again.

    Only a death can be revived, and only the weekly job may do it: the rule has
    to have passed the gate on bars it had never seen while it was dead. It
    comes back smaller than it started — `REVIVE_R` is half of `STAKE_START_R` —
    so coming back is not a reset.
    """
    if state is None or getattr(state, "died_at", None) is None:
        return False
    state.enabled = 1
    state.stake_r = REVIVE_R
    state.dry_sessions = 0
    state.died_at = None
    state.stake_at = now or datetime.now(timezone.utc)
    state.consecutive_failures = 0
    return True


def fund_challenger(
    session, parent: str, params: dict | None = None, now: datetime | None = None
) -> dict | None:
    """A rule that doubled its bankroll buys a challenger into the world.

    The challenger is a new rule of the same family — the same function, with
    the parameterisation the parent's own walk-forward scored second best —
    funded with `SPAWN_COST_R` taken out of the parent's bankroll. It is a rule
    like any other from that moment: gated on its own evidence, sized by its own
    bankroll and killed by its own record. Nothing about the spawn is free, and
    the book holds `MAX_FUNDED` funded rules at most.
    """
    from ..db.models import StrategyState

    now = now or datetime.now(timezone.utc)
    if not enforced():
        return None
    state = session.get(StrategyState, parent)
    if state is None or not state.enabled or state.stake_r is None or is_dead(state):
        return None
    # Only profit funds a spawn: the bankroll has to have doubled on what it
    # made, not merely be above what it was given.
    if float(state.stake_r) < SPAWN_STAKE_R:
        return None

    rows = session.query(StrategyState).all()
    funded = [row for row in rows if row.enabled and (row.stake_r or 0.0) > 0]
    if len(funded) >= MAX_FUNDED:
        return None

    children = [
        row.name
        for row in rows
        if "#" in (row.name or "") and row.name.split("#")[0] == parent
    ]
    name = f"{parent}#{len(children) + 2}"
    if session.get(StrategyState, name) is not None:
        return None

    state.stake_r = round(float(state.stake_r) - SPAWN_COST_R, 4)
    session.add(
        StrategyState(
            name=name,
            enabled=1,
            consecutive_failures=0,
            last_score=None,
            note=f"funded by {parent}: {SPAWN_COST_R:g}R of its own bankroll",
            params_json=json.dumps(params, sort_keys=True) if params else None,
            updated_at=now,
            parent=parent,
            stake_r=SPAWN_COST_R,
            stake_at=now,
            dry_sessions=0,
        )
    )
    return {
        "strategy": name,
        "parent": parent,
        "stake_r": SPAWN_COST_R,
        "params": params,
        "parent_stake_r": state.stake_r,
    }



def edge_factor(record: dict | None) -> tuple[float, str]:
    """The tape's tilt on the bet, and the words for it."""
    verdict = (record or {}).get("verdict")
    if verdict == "tape agrees":
        return AGREE_BOOST, verdict
    if verdict == "tape disagrees":
        return DISAGREE_CUT, verdict
    return 1.0, verdict or "no live record"


def bankroll_factor(stake_r: float | None) -> float:
    """How much of a normal position the bankroll can carry.

    None is a rule that has never been settled — untested, so untitled: it bets
    the normal size until its own record says otherwise.
    """
    if stake_r is None:
        return 1.0
    if float(stake_r) <= 0:
        return 0.0
    return min(MAX_SIZE_FACTOR, max(MIN_SIZE_FACTOR, float(stake_r) / STAKE_START_R))


def size_factor(record: dict | None, stake_r: float | None) -> float:
    """The multiplier on a normal position: what it earned, times what it has.

    0.0 is not a small bet, it is no bet: a rule with nothing left to stake does
    not trade at all.
    """
    if stake_r is not None and float(stake_r) <= 0:
        return 0.0
    if not enforced():
        return 1.0
    edge, _ = edge_factor(record)
    return round(min(MAX_TOTAL_FACTOR, edge * bankroll_factor(stake_r)), 4)


def sizing(records: dict | None = None, session=None) -> dict[str, dict]:
    """What each rule has earned the right to risk this cycle.

    `{strategy: {"factor": 0.69, "note": "tape agrees · bankroll 7.1R of 8"}}`,
    read once per cycle by the orchestrator and handed to the decision agent:
    the factor scales the size and votes in the ranking, and a factor of zero
    removes the rule from the cycle entirely.
    """
    from ..db.models import StrategyState
    from . import live_edge

    own_session = session is None
    if own_session:
        session = open_session()
    rows = {}
    if session is not None:
        try:
            rows = {row.name: row for row in session.query(StrategyState).all()}
        finally:
            if own_session:
                session.close()

    if records is None:
        try:
            records = live_edge.scorecard()["strategies"]
        except Exception:  # noqa: BLE001 — the tape tilts the bet, it does not gate it
            logger.warning("could not replay the live record for sizing", exc_info=True)
            records = {}

    out: dict[str, dict] = {}
    for name in sorted(set(rows) | set(records)):
        row = rows.get(name)
        record = records.get(name)
        stake_r = None if row is None else row.stake_r
        edge, verdict = edge_factor(record)
        bits = [verdict]
        if stake_r is not None:
            bits.append(f"bankroll {float(stake_r):.1f}R of {STAKE_START_R:g}")
        out[name] = {
            "factor": size_factor(record, stake_r),
            "stake_r": None if stake_r is None else float(stake_r),
            "edge": edge,
            "note": " · ".join(bits),
        }
    return out

