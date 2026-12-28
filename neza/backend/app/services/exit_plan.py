"""The exit plan: how much is at risk, where the stop sits, and where the take-profit is.

Every entry gets one. Before this module the stop was a flat 5% and the target a
flat 10% for every instrument on earth, computed from a hardcoded percentage
rather than from how much the thing actually moves. On a name with a 3% daily
range that stop sits inside one day's noise, so a correct call still gets
stopped out; on a quiet name it risks 5% to make 10% when the real bar for a
2.5R trade is much closer.

Three ideas do the work:

* **R** — one unit of risk. The stop distance *is* R. Everything the position
  manager does (breakeven at +1R, half off at +1R, trail at +2R) is measured in
  R, so a trade is judged against what it was willing to lose, not against a
  percentage that ignores volatility.
* **Risk-first sizing** — the position is sized so that a stop-out costs a fixed
  fraction of NAV. A wide, volatile instrument therefore buys a smaller position
  rather than an equally-sized, far riskier one.
* **Volatility-scaled placement** — the stop is 2 ATR away and the target 2.5R
  away, so both scale with the instrument instead of being decimals.

Plans persist in the flag table because a restart must not forget where a
position's stop belongs.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from ..schemas.agent import (
    DEFAULT_OPTION_MAX_CONTRACTS,
    DEFAULT_OPTION_PREMIUM_PCT,
)

logger = logging.getLogger(__name__)

# Stop distance, in daily volatility units. Two sigma is far enough outside the
# noise that a normal day does not take the trade out, and close enough that the
# resulting position is still a real size.
STOP_ATR_MULT = 2.0
# Reward multiple. 2.5R on a 2 ATR stop means the target sits 5 ATR away: a
# genuine trend move, not a scalp that fees will eat.
TARGET_R_MULT = 2.5
# Fraction of NAV lost if the stop is hit, before the confidence tilt.
RISK_PER_TRADE = 0.0075
# Position size bounds as a fraction of NAV. The floor keeps a trade large
# enough that slippage is not the whole P/L; the ceiling keeps one wide-stop
# instrument from becoming the portfolio.
MIN_NOTIONAL_PCT = 0.015
MAX_NOTIONAL_PCT = 0.12
# Crypto's realized volatility is several times an equity's and its evidence is
# thinner, so the same signal buys half the exposure.
CRYPTO_SIZE_FACTOR = 0.5
# A stop closer than this is inside the spread; wider than this is a lottery
# ticket rather than a risk-managed position.
MIN_STOP_PCT = 0.010
MAX_STOP_PCT = 0.15
# Trailing distance once a position is running.
TRAIL_R_MULT = 1.5
# Fraction of the position taken off at +1R — the half that makes a winner real
# and pays for the losers.
PARTIAL_AT_R = 1.0
PARTIAL_FRACTION = 0.5

# --- options ----------------------------------------------------------------
# A long option has nowhere to put a stop order and nothing to trail: the debit
# is the whole loss, so 1R *is* the premium paid. What the plan still needs is
# where to take the loss while there is still something left (−50% of the
# debit, the conventional long-premium stop), where to bank the winner, and how
# to keep the rest of it. The ladder is the share ladder read in premium:
#   −50% of the debit  → the stop (checked every cycle, nothing rests)
#   +50% of the debit  → +1R: bank half the contracts (or the only one) and
#                        move the stop on the remainder to the debit, so what
#                        is left can only be given back as a winner
#   +100% of the debit → the target: close the remainder at the market
# 1R is half the debit, so +1R is a 50% gain and the target is 2R against a
# half-debit stop — the same arithmetic the share plan uses.
OPTION_STOP_R = 0.5
OPTION_TARGET_R = 1.0
# A premium moves fast: 10% of the debit in a day is unremarkable. This is only
# the display/scale number for the plan's `atr` field — no stop is placed off it.
OPTION_DAILY_MOVE = 0.10
# Exit at least this many days before expiry. Alpaca auto-exercises anything
# that finishes in the money by a cent, and a short-dated contract that is
# still open on expiry day is a stock position nobody chose.
EXPIRY_BUFFER_DAYS = 2

_FLAG_PREFIX = "exit_plan:"


def bare(symbol: str) -> str:
    return symbol.replace("/", "").upper()


@dataclass
class ExitPlan:
    """The risk contract for one open position."""

    symbol: str
    side: str                     # "buy" | "sell"
    entry: float
    stop: float
    target: float
    atr: float                    # one daily move, in price units
    risk_per_unit: float          # abs(entry - stop) == 1R
    quantity: float               # size at entry
    opened_at: str
    strategy_id: str | None = None
    max_hold_days: int = 30
    partial_done: bool = False
    peak: float | None = None     # best price since entry, for the trail
    news_score: float | None = None
    history: list[str] = field(default_factory=list)
    # "equity" | "crypto" | "option". An option plan is in *dollars per
    # contract* throughout (entry = the debit), which is the one thing the
    # manager must not confuse with a share price.
    instrument: str = "equity"
    expiry: str | None = None    # ISO date; options only — the hard deadline
    # Empty book reads in a row while this plan was live. The manager prunes an
    # orphan only after several of them (PositionManagerAgent's
    # `PRUNE_EMPTY_READS`) because a single missed read used to throw the
    # contract away and let the next adoption invent a new one.
    missed_reads: int = 0

    # --- derived values -------------------------------------------------
    @property
    def direction(self) -> int:
        return 1 if self.side == "buy" else -1

    def r_multiple(self, price: float) -> float:
        """How many R the position is up (negative when it is losing)."""
        if self.risk_per_unit <= 0:
            return 0.0
        return self.direction * (price - self.entry) / self.risk_per_unit

    def new_peak(self, price: float) -> float:
        peak = self.peak if self.peak is not None else self.entry
        return max(peak, price) if self.direction > 0 else min(peak, price)

    def stop_for(self, price: float) -> float:
        """The stop this position should have at `price`, ratcheted, never looser.

        Below +1R the original stop stands. At +1R the trade is moved to
        breakeven, because a winner that turns into a loser is the single most
        expensive thing an autonomous system does. Beyond +2R it trails one and
        a half R behind the best print, so a trend is given room to keep paying
        while the give-back stays bounded.
        """
        r = self.r_multiple(price)
        peak = self.new_peak(price)
        if r >= 2.0:
            trail = peak - self.direction * TRAIL_R_MULT * self.risk_per_unit
            candidate = max(trail, self.entry) if self.direction > 0 else min(trail, self.entry)
        elif r >= 1.0:
            candidate = self.entry
        else:
            candidate = self.stop
        # A stop only ever tightens. Widening one to fit a worse price would
        # convert a managed position back into an open-ended bet.
        if self.direction > 0:
            return max(self.stop, candidate)
        return min(self.stop, candidate)

    def target_hit(self, price: float) -> bool:
        return price >= self.target if self.direction > 0 else price <= self.target

    def age_days(self, now: datetime | None = None) -> float:
        now = now or datetime.now(timezone.utc)
        try:
            opened = datetime.fromisoformat(self.opened_at.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return 0.0
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        return max((now - opened).total_seconds() / 86_400.0, 0.0)

    def time_stop_hit(self, now: datetime | None = None) -> bool:
        return self.max_hold_days > 0 and self.age_days(now) >= self.max_hold_days

    def partial_quantity(self, held: float) -> float:
        """How much to sell at +1R. Never more than is actually held."""
        if self.partial_done or held <= 0:
            return 0.0
        return round(held * PARTIAL_FRACTION, 8)

    def option_bank_quantity(self, held: float) -> float:
        """Contracts to sell at +1R: half of them, and never a fraction of one.

        A share can be halved to eight decimals; a contract cannot. Half the
        position rounded down is the bank, and a single contract — the one size
        with nothing to halve — is sold whole. The +1R rule says a trade that
        has paid gets paid; a contract that is up a half cannot be scaled out of
        one contract at a time.
        """
        if self.partial_done or held <= 0:
            return 0.0
        whole = float(math.floor(held))
        half = math.floor(whole * PARTIAL_FRACTION)
        return float(half) if half > 0 else whole


def daily_move(symbol: str, price: float, lookback: int = 20) -> float:
    """One-day move in price units — the ATR proxy used to place exits.

    Close-to-close sigma rather than true range: the pipeline carries closes for
    every symbol (including synthetic fallbacks), while high/low only exist for
    the batch bar fetches. For a random walk the two agree closely enough to
    place a stop, and this cannot fail on a symbol the provider does not serve.
    """
    from . import universe

    try:
        returns = universe.returns_series(symbol).to_numpy()
    except Exception:  # noqa: BLE001 — an unpriced symbol must not break the loop
        return price * MAX_STOP_PCT / STOP_ATR_MULT
    if len(returns) == 0 or price <= 0:
        return price * MAX_STOP_PCT / STOP_ATR_MULT

    window = returns[-lookback:] if len(returns) >= lookback else returns
    mean = float(window.mean())
    sigma = float(((window - mean) ** 2).mean()) ** 0.5
    # A degenerate or absurd sigma (a halted name, a single print) would place
    # the stop at zero or a mile away, so it is clamped to a tradable band.
    lo = price * MIN_STOP_PCT / STOP_ATR_MULT
    hi = price * MAX_STOP_PCT / STOP_ATR_MULT
    return min(max(sigma * price, lo), hi)


def build(
    *,
    symbol: str,
    price: float,
    nav: float,
    confidence: float,
    side: str = "buy",
    strategy_id: str | None = None,
    max_hold_days: int = 30,
    news_score: float | None = None,
    now: datetime | None = None,
    target_weight: float = 1.0,
    size_factor: float = 1.0,
) -> ExitPlan | None:
    """Size the trade from its own risk and place stop + target off volatility."""
    if price <= 0 or nav <= 0:
        return None
    weight = min(max(float(target_weight), 0.0), 1.0)
    if weight <= 0.0:
        return None  # the strategy asked for no exposure today
    # What the rule has earned the right to risk (`services/stake`): the bankroll
    # and the tape's verdict, as one multiplier. Zero is not a small bet, it is a
    # rule with nothing left to stake, and it gets no trade at all.
    tilt = float(size_factor)
    if tilt <= 0.0:
        return None

    atr = daily_move(symbol, price)
    risk_per_unit = STOP_ATR_MULT * atr
    # Confidence tilts the bet between 60% and 100% of the risk budget. It never
    # turns a weak signal into a large one — that is how a noisy model blows up.
    conf = min(max(confidence, 0.0), 1.0)
    budget = nav * RISK_PER_TRADE * (0.6 + 0.4 * conf) * weight * tilt
    quantity = budget / risk_per_unit

    notional = quantity * price
    # The cap has to carry the same confidence tilt as the risk budget. Without
    # it, any name whose 2 ATR stop is close enough pins to the ceiling and every
    # confidence ends up the same size — the budget stops mattering entirely.
    max_notional = nav * MAX_NOTIONAL_PCT * (0.6 + 0.4 * conf) * weight * tilt
    if "/" in symbol:
        max_notional *= CRYPTO_SIZE_FACTOR
    # The floor is deliberately not tilted: it exists so a trade is worth the
    # slippage at all, and a rule on half a bankroll still has to clear it.
    min_notional = nav * MIN_NOTIONAL_PCT * weight
    if notional > max_notional:
        quantity = max_notional / price
    elif notional < min_notional:
        quantity = min_notional / price

    quantity = round(quantity, 8 if "/" in symbol else 4)
    if quantity <= 0:
        return None

    direction = 1 if side == "buy" else -1
    stop = round(price - direction * risk_per_unit, 4)
    target = round(price + direction * TARGET_R_MULT * risk_per_unit, 4)
    return ExitPlan(
        symbol=symbol,
        side=side,
        entry=round(price, 4),
        stop=stop,
        target=target,
        atr=round(atr, 6),
        risk_per_unit=round(risk_per_unit, 6),
        quantity=quantity,
        opened_at=(now or datetime.now(timezone.utc)).isoformat(),
        strategy_id=strategy_id,
        max_hold_days=max_hold_days,
        peak=round(price, 4),
        news_score=news_score,
    )


def option_premium_budget(
    *,
    nav: float,
    confidence: float,
    premium_pct: float = DEFAULT_OPTION_PREMIUM_PCT,
    target_weight: float = 1.0,
    size_factor: float = 1.0,
) -> float:
    """The most premium one option idea may risk, in dollars.

    Shared by the selector's cost cap and by `build_option` so that the two can
    never disagree: a contract above this cannot be bought even once, and sizing
    divides exactly this number by the debit. `size_factor` is the rule's own
    claim on the budget (`services/stake`), the same tilt the share path gets.
    """
    weight = min(max(float(target_weight), 0.0), 1.0)
    conf = min(max(confidence, 0.0), 1.0)
    return max(nav, 0.0) * premium_pct * (0.6 + 0.4 * conf) * weight * max(float(size_factor), 0.0)


def build_option(
    *,
    contract: str,
    cost: float,
    nav: float,
    confidence: float,
    dte: int,
    expiry: str | None = None,
    strategy_id: str | None = None,
    news_score: float | None = None,
    now: datetime | None = None,
    target_weight: float = 1.0,
    premium_pct: float = DEFAULT_OPTION_PREMIUM_PCT,
    max_contracts: int = DEFAULT_OPTION_MAX_CONTRACTS,
    size_factor: float = 1.0,
) -> ExitPlan | None:
    """Size a long-premium trade in whole contracts.

    A contract is indivisible and its debit is the entire loss, so 1R is the
    debit and the size is just "how many debits fit the premium budget". There
    is no fractional contract to round to, so the answer floors — and when not
    even one contract fits, there is no trade rather than a dust order.

    `cost` is dollars per contract (premium × 100), and every number on the
    returned plan is in the same unit: entry = the debit, stop = −50% of it,
    target = a double.
    """
    if cost <= 0 or nav <= 0 or float(size_factor) <= 0.0:
        return None
    budget = option_premium_budget(
        nav=nav,
        confidence=confidence,
        premium_pct=premium_pct,
        target_weight=target_weight,
        size_factor=size_factor,
    )
    quantity = min(float(math.floor(budget / cost)), float(max(1, max_contracts)))
    if quantity <= 0:
        return None

    risk_per_unit = cost * OPTION_STOP_R
    stop = round(cost - risk_per_unit, 4)
    target = round(cost + OPTION_TARGET_R * cost, 4)
    hold_days = max(int(dte) - EXPIRY_BUFFER_DAYS, 1)
    return ExitPlan(
        symbol=contract,
        side="buy",
        entry=round(cost, 4),
        stop=stop,
        target=target,
        atr=round(cost * OPTION_DAILY_MOVE, 6),
        risk_per_unit=round(risk_per_unit, 6),
        quantity=quantity,
        opened_at=(now or datetime.now(timezone.utc)).isoformat(),
        strategy_id=strategy_id,
        max_hold_days=hold_days,
        peak=round(cost, 4),
        news_score=news_score,
        instrument="option",
        expiry=expiry,
    )


# --- persistence ------------------------------------------------------------

def save(plan: ExitPlan) -> None:
    from .flags import set_flag

    set_flag(_FLAG_PREFIX + bare(plan.symbol), json.dumps(asdict(plan)))


def load(symbol: str) -> ExitPlan | None:
    from .flags import get_flag

    raw = get_flag(_FLAG_PREFIX + bare(symbol))
    if not raw:
        return None
    try:
        return ExitPlan(**json.loads(raw))
    except (ValueError, TypeError):
        logger.warning("unreadable exit plan for %s; treating as unmanaged", symbol)
        return None


def clear(symbol: str) -> None:
    """Forget a flat position's plan.

    An orphan plan would otherwise re-arm a stop against a position that no
    longer exists — the same failure the stop orphan-cleanup exists to prevent.
    """
    from .flags import set_flag

    set_flag(_FLAG_PREFIX + bare(symbol), "")


def list_plans() -> list[dict]:
    """Every stored plan as a plain dict — for the dashboard's level overlay.

    Plans are flag rows keyed `exit_plan:<bare symbol>`; a corrupt or empty
    row is skipped rather than failing the whole list.
    """
    from ..db import get_session
    from ..db.models import SystemFlag

    out: list[dict] = []
    try:
        session = get_session()
        try:
            rows = (
                session.query(SystemFlag)
                .filter(SystemFlag.name.like(_FLAG_PREFIX + "%"))
                .all()
            )
            for row in rows:
                if not row.value:
                    continue
                try:
                    plan = ExitPlan(**json.loads(row.value))
                except (ValueError, TypeError):
                    continue
                out.append(asdict(plan))
        finally:
            session.close()
    except Exception:  # noqa: BLE001 — an unreadable store must not break the screen
        logger.warning("could not list exit plans", exc_info=True)
    return out


def record(plan: ExitPlan, note: str) -> None:
    """Append to the plan's own audit trail, newest last, bounded.

    A note that repeats the one before it is not appended. Alpaca refuses a GTC
    stop on a fractional position, so the manager's `day` stop is dropped by the
    venue overnight and re-armed on every tick; each re-arm wrote the same
    sentence, and the eight-line trail was nothing but that sentence — the bank,
    the trail and the breakeven move it used to show were pushed out within a
    couple of hours. The `history` field is a record of what *changed*, so a run
    of identical lines collapses to its first.
    """
    if plan.history and plan.history[-1].split(" ", 1)[-1] == note:
        return
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%SZ")
    plan.history = (plan.history + [f"{stamp} {note}"])[-8:]

