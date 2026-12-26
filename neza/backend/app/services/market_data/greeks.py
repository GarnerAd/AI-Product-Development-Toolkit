"""Black-Scholes delta: the model fallback for a contract the feed will not quote.

The indicative options feed returns greeks for only part of the chain — one
measured SPY expiry had them on 373 of 664 contracts — and the OPRA feed, which
has them for all of it, answers 403 without a signed agreement. So a selection
can easily find no vendor delta at all, and "no delta" must not mean "no trade
possible": it means the delta is modelled from realized volatility instead, and
the decision records that it was (`delta_source="model"`).

Delta is only ever used to pick a strike inside a band, never to price a
contract, so the honest accuracy of this function is far better than it needs to
be. It is pure `math` — no numpy, no scipy — so it is trivially testable and
importable from anywhere.
"""
from __future__ import annotations

import datetime as dt
import math

SQRT_2 = math.sqrt(2.0)


def _norm_cdf(x: float) -> float:
    """Standard normal CDF. `erf` is in the standard library; nothing else is needed."""
    return 0.5 * (1.0 + math.erf(x / SQRT_2))


def _intrinsic_delta(spot: float, strike: float, right: str) -> float:
    """The delta of a contract with no time left, which is the intrinsic answer.

    A deep in-the-money call moves with the stock (1.0), a deep out-of-the-money
    one does not (0.0), and at the strike it is a coin toss (0.5) — putting the
    result halfway between the two.
    """
    if right == "call":
        if spot > strike:
            return 1.0
        return 0.5 if spot == strike else 0.0
    if spot < strike:
        return -1.0
    return -0.5 if spot == strike else 0.0


def bs_delta(
    spot: float,
    strike: float,
    t_years: float,
    vol: float,
    right: str = "call",
    *,
    rate: float = 0.0,
) -> float:
    """Black-Scholes delta, signed: calls positive, puts negative.

    `rate` defaults to zero. Carry moves delta by roughly a hundredth on a
    30-day contract — far inside the tolerance of "is this a 0.35-delta call" —
    and the loop carries no risk-free feed to take it from.

    Degenerate inputs (an expiring contract, a missing vol, a zero price) have
    no closed-form delta, so they fall back to the intrinsic answer rather than
    returning NaN or raising into a trading decision.
    """
    right = (right or "call").lower()
    if spot <= 0 or strike <= 0 or t_years <= 0 or vol <= 0:
        return _intrinsic_delta(spot, strike, right)

    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    if right == "put":
        return _norm_cdf(d1) - 1.0
    return _norm_cdf(d1)


def days_to_expiry(expiry: str, today: dt.date | None = None) -> int:
    """Calendar days from `today` to an ISO expiry date; 0 when unreadable.

    Calendar days, not trading days: that is how an option's clock actually
    runs, and it is the same count the DTE window is expressed in.
    """
    if not expiry:
        return 0
    try:
        end = dt.date.fromisoformat(str(expiry)[:10])
    except (TypeError, ValueError):
        return 0
    return max((end - (today or dt.date.today())).days, 0)


def years_to_expiry(expiry: str, today: dt.date | None = None) -> float:
    """`days_to_expiry` in years, the unit `bs_delta` needs."""
    return days_to_expiry(expiry, today) / 365.0