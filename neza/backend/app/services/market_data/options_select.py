"""Pick one listed contract for a directional idea — deterministically.

No strategy and no LLM ever names a strike. A strategy proposes a *name and a
direction*; this module turns that into one concrete contract it can justify
line by line:

1. **The catalogue** (`contracts_for`) restricts to active, tradable contracts
   inside the DTE window, and only those that clear the open-interest floor —
   open interest is the only exit that is not the market maker's bid.
2. **The quote** (`quotes_for_expiry`) then has to be two-sided and tight: a
   contract nobody is quoting cannot be bought, and one nobody is bidding on
   cannot be sold.
3. **The expiry** is the one nearest the idea's holding period (`target_dte`),
   preferring a contract that outlives the thesis: a 30-day idea wants ~30 DTE,
   not the front week, or theta arrives before the thesis has time to pay. With
   no target — or nothing qualifying at it — the nearest expiry still wins.
4. **The strike** is the one whose delta sits closest to a target (0.35 by
   default — meaningful participation without paying for a lottery ticket),
   with open interest, spread and cost breaking the tie in that order.
5. **The delta** comes from the vendor when the feed has it and from the
   Black-Scholes model when it does not, and the selection records which. The
   indicative feed quotes greeks for part of the chain only, so "no vendor
   greek" is an ordinary case, not a failure.

Nothing here raises into a trading decision: every failure mode answers None,
which the caller reads as "this idea cannot be expressed in options today" —
and the equity trade is still available.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from ...schemas.agent import (
    CONTRACT_MULTIPLIER,
    DEFAULT_OPTION_DTE_MAX,
    DEFAULT_OPTION_DTE_MIN,
    DEFAULT_OPTION_MIN_OPEN_INTEREST,
    DEFAULT_OPTION_SPREAD_PCT,
)
from . import options
from .greeks import bs_delta

# How many expiries to try before giving up. The expiry that best serves the
# idea (the nearest one, or the nearest that outlives the hold) wins as soon as
# it quotes, so this bound only bites when the first few in that order are
# listed but not quoted — rare, and each attempt is one request.
MAX_EXPIRY_TRIES = 3
# |delta| band a long-premium swing idea lives in. Below 0.20 the contract is a
# lottery ticket that needs a lot to go right; above 0.60 the premium is mostly
# intrinsic and the leverage the trade was for has gone.
DELTA_BAND = (0.20, 0.60)
DEFAULT_TARGET_DELTA = 0.35
# Realized vol window for the model-delta fallback: three months of daily
# closes, the standard compromise between stable and current.
VOL_LOOKBACK = 60


@dataclass(frozen=True)
class Selection:
    """The contract chosen for an idea, with the evidence behind the choice."""

    underlying: str
    contract: str        # OCC symbol
    expiry: str          # ISO date
    right: str           # "call" | "put"
    strike: float
    bid: float
    ask: float
    mid: float           # per-share premium the limit is placed at
    cost: float          # dollars for one contract: mid × multiplier
    delta: float         # signed: puts are negative
    delta_source: str    # "vendor" | "model"
    spread_pct: float    # (ask − bid) / mid
    open_interest: int
    dte: int             # calendar days to expiry, from `today`


def realized_volatility(underlying: str) -> float | None:
    """Annualised realized vol from *real* closes, or None when data is synthetic.

    The model delta needs a vol, and the only vol the loop can honestly compute
    is the underlying's own recent history. `universe.close_series` falls back
    to a seeded random walk for a symbol it cannot fetch, which would turn a
    modelled greek into a fiction — so this reads `real_close_series`, which
    never falls back, and answers None instead. The same rule the risk gate
    applies to prices applies here to volatility.
    """
    from .. import universe
    from ..indicators.technical import realized_vol

    try:
        series = universe.real_close_series(underlying)
    except Exception:  # noqa: BLE001 — no history means no model greek
        return None
    if series is None or len(series) < 25:
        return None
    returns = series.pct_change().dropna().tail(VOL_LOOKBACK)
    vol = realized_vol(returns.to_numpy())
    return vol if vol > 0 else None


def select(
    underlying: str,
    spot: float,
    right: str = "call",
    *,
    vol: float | None = None,
    dte_min: int = DEFAULT_OPTION_DTE_MIN,
    dte_max: int = DEFAULT_OPTION_DTE_MAX,
    target_dte: int | None = None,
    min_open_interest: int = DEFAULT_OPTION_MIN_OPEN_INTEREST,
    max_spread_pct: float = DEFAULT_OPTION_SPREAD_PCT,
    target_delta: float = DEFAULT_TARGET_DELTA,
    max_cost: float | None = None,
    today: dt.date | None = None,
) -> Selection | None:
    """The one contract to buy for `underlying`, or None if nothing qualifies.

    `spot` is the underlying's live price and is only used for the model delta
    fallback. `vol` is the annualised realized vol for that same fallback:
    without it a contract with no vendor delta is skipped rather than guessed.
    `max_cost` is the most one contract may cost (the per-trade premium budget)
    — a contract above it cannot be bought even once, so choosing it would only
    produce a decision the risk gate has to refuse. `target_dte` is the idea's
    horizon: the expiry chosen is the one nearest it, preferring a contract
    that outlives the hold. None keeps the nearest-expiry default.
    """
    right = (right or "call").lower()
    if right not in {"call", "put"}:
        return None
    if not underlying or spot is None or spot <= 0:
        return None
    today = today or dt.date.today()

    catalogue = options.contracts_for(
        underlying, dte_min=dte_min, dte_max=dte_max, right=right, today=today
    )
    # Tradable + liquid first: no quote request is spent on a contract that
    # could not be exited if it worked.
    eligible = [
        c for c in catalogue
        if c.tradable and (c.open_interest or 0) >= min_open_interest
    ]
    if not eligible:
        return None

    by_expiry: dict[str, list[options.OptionContract]] = {}
    for contract in eligible:
        by_expiry.setdefault(contract.expiry, []).append(contract)

    def _expiry_order(expiry: str) -> tuple:
        """Sort key for the expiries: which one serves the idea best.

        No target: the nearest expiry first, exactly as before. With a target:
        the nearest expiry that *outlives* the hold, because a contract that
        expires on day 23 of a 30-day thesis is closed by the expiry deadline
        rather than by the idea's own exit — and the deadline costs whatever
        theta has already charged. A tie (23 vs 37 days for a 30-day hold)
        therefore goes to the longer one; when nothing at or beyond the target
        qualifies, the nearest shorter expiry is still available.
        """
        dte = (dt.date.fromisoformat(expiry) - today).days
        if target_dte is None:
            return (dte, expiry)
        return (0 if dte >= target_dte else 1, abs(dte - target_dte), expiry)

    for expiry in sorted(by_expiry, key=_expiry_order)[:MAX_EXPIRY_TRIES]:
        quotes = {q.symbol: q for q in options.quotes_for_expiry(underlying, expiry)}
        best = _best_in_expiry(
            by_expiry[expiry],
            quotes,
            underlying=underlying,
            right=right,
            spot=spot,
            vol=vol,
            target_delta=target_delta,
            max_spread_pct=max_spread_pct,
            max_cost=max_cost,
            today=today,
        )
        if best is not None:
            return best
    return None


def _best_in_expiry(
    contracts: list[options.OptionContract],
    quotes: dict[str, options.OptionContract],
    *,
    underlying: str,
    right: str,
    spot: float,
    vol: float | None,
    target_delta: float,
    max_spread_pct: float,
    max_cost: float | None,
    today: dt.date,
) -> Selection | None:
    """The best quotable contract in one expiry, or None when none qualifies."""
    ranked: list[tuple[tuple, Selection]] = []
    for contract in contracts:
        quote = quotes.get(contract.symbol)
        if quote is None:
            continue
        bid, ask = quote.bid, quote.ask
        # A quote with no bid is not a market: the only price on offer is the
        # one we would have to pay, and there may be no way back out.
        if not bid or not ask or bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / 2.0
        if mid <= 0:
            continue
        spread_pct = (ask - bid) / mid
        if spread_pct > max_spread_pct:
            continue
        cost = mid * (contract.multiplier or CONTRACT_MULTIPLIER)
        if max_cost is not None and cost > max_cost:
            continue

        dte = (dt.date.fromisoformat(contract.expiry) - today).days
        resolved = _delta_for(contract, quote, right=right, spot=spot, vol=vol, dte=dte)
        if resolved is None:
            continue
        delta, delta_source = resolved
        if not (DELTA_BAND[0] <= abs(delta) <= DELTA_BAND[1]):
            continue

        selection = Selection(
            underlying=underlying,
            contract=contract.symbol,
            expiry=contract.expiry,
            right=right,
            strike=contract.strike,
            bid=float(bid),
            ask=float(ask),
            mid=round(mid, 4),
            cost=round(cost, 4),
            delta=round(delta, 4),
            delta_source=delta_source,
            spread_pct=round(spread_pct, 4),
            open_interest=int(contract.open_interest or 0),
            dte=dte,
        )
        # Nearest delta first, to the cent of delta; then the most open
        # interest (the deepest exit), the tightest spread, and finally the
        # cheapest premium. Ties are broken by something real, never by the
        # order the venue happened to list contracts in.
        key = (
            round(abs(abs(delta) - target_delta), 2),
            -selection.open_interest,
            selection.spread_pct,
            selection.cost,
        )
        ranked.append((key, selection))

    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    return ranked[0][1]


def _delta_for(
    contract: options.OptionContract,
    quote: options.OptionContract,
    *,
    right: str,
    spot: float,
    vol: float | None,
    dte: int,
) -> tuple[float, str] | None:
    """(delta, source) for a contract — vendor first, model second, None last.

    The sign is normalised here: calls positive, puts negative. A vendor that
    reports a put's delta unsigned would otherwise rank identically to its call
    twin, and a decision carrying "+0.35" for a put is a lie in the audit trail.
    """
    raw = quote.delta
    if raw is not None and abs(raw) > 1e-9:
        delta, source = float(raw), "vendor"
    elif vol is not None and vol > 0 and dte > 0:
        delta, source = bs_delta(spot, contract.strike, dte / 365.0, vol, right), "model"
    else:
        return None
    return (-abs(delta) if right == "put" else abs(delta)), source