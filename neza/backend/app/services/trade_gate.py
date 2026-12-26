"""Pre-trade gate for manual orders (the "hybrid" model).

The bot's own orders go through `RiskAgent.check()`, which can reject outright.
A manual ticket cannot work that way — a terminal that refuses to let you press
BUY is not a terminal — so this gate splits the rules into two classes:

* **blockers** — arithmetically impossible or unsafe to allow: no buying power,
  selling more than you hold, crypto not enabled on the account, the kill switch.
  These cannot be overridden in either mode.
* **warnings** — policy opinions from the same `RiskLimits` the bot obeys
  (position cap, stop-loss, concentration, market hours). Overridable in PAPER,
  hard-enforced in LIVE.

That is deliberately weaker than the bot's path: a human with an override can
exceed a position cap in paper, and cannot do so with real money.
"""
from __future__ import annotations

from ..config import option_limit_overrides
from ..schemas.agent import RiskLimits
from ..schemas.broker import GateReport

# Shared with the RiskAgent so the two cannot drift apart — including the option
# money caps, which the environment can move.
LIMITS = RiskLimits(**option_limit_overrides())

# A single manual order above this share of equity is worth flagging; below it,
# warnings would fire on every trade and train the operator to ignore them.
CONCENTRATION_WARN_PCT = 0.05


def evaluate(
    *,
    symbol: str,
    side: str,
    quantity: float,
    order_type: str,
    limit_price: float | None,
    stop_loss: float | None,
    last_price: float | None,
    equity: float,
    buying_power: float,
    held_quantity: float,
    held_market_value: float,
    crypto_status: str | None,
    market_open: bool,
    kill_switch: bool,
    mode: str,
) -> GateReport:
    """Return blockers and warnings for a proposed manual order."""
    blockers: list[str] = []
    warnings: list[str] = []
    is_crypto = "/" in symbol

    if kill_switch:
        blockers.append("kill switch is active — all trading is halted")

    if quantity <= 0:
        blockers.append("quantity must be greater than zero")

    # A limit order is valued at the limit, a market order at the last print.
    reference = limit_price if order_type == "limit" else last_price
    if reference is None or reference <= 0:
        blockers.append("no usable price for this symbol yet")
        reference = None
    order_value = quantity * (reference or 0.0)

    if is_crypto:
        status = (crypto_status or "unknown").upper()
        if status != "ACTIVE":
            blockers.append(f"crypto trading is not enabled on this account ({status.lower()})")
    elif reference is not None and reference < LIMITS.min_price:
        # Penny screen applies to equities only: XRP at 0.78 is not a penny stock.
        blockers.append(f"price {reference:.2f} is below the ${LIMITS.min_price:.2f} minimum")

    if side == "sell" and quantity > held_quantity + 1e-9:
        blockers.append(f"cannot sell {quantity:g} — you hold {held_quantity:g}")

    if side == "buy" and order_value > buying_power:
        blockers.append(
            f"order value {order_value:,.2f} exceeds buying power {buying_power:,.2f}"
        )

    if equity > 0:
        projected = held_market_value + (order_value if side == "buy" else -order_value)
        pos_limit = LIMITS.max_position_pct * equity
        if abs(projected) > pos_limit:
            message = (
                f"position would be {abs(projected) / equity:.0%} of equity, "
                f"above the {LIMITS.max_position_pct:.0%} cap"
            )
            (blockers if mode == "live" else warnings).append(message)

        if order_value / equity > CONCENTRATION_WARN_PCT:
            warnings.append(f"{order_value / equity:.1%} of equity in a single order")

    if LIMITS.require_stop_loss and side == "buy" and not is_crypto:
        if stop_loss is None:
            message = "no stop-loss attached — the bot's rules require one"
            (blockers if mode == "live" else warnings).append(message)
        elif reference is not None and stop_loss >= reference:
            # A stop above the entry would fire immediately.
            blockers.append(
                f"stop-loss {stop_loss:.2f} must be below the entry price {reference:.2f} for a buy"
            )

    if not market_open and not is_crypto:
        warnings.append(
            "US market is closed — a DAY order queues until the open and may be "
            "cancelled at the close"
        )

    # A message that landed in both lists should read once, as a blocker.
    if blockers:
        warnings = [w for w in warnings if w not in blockers]

    return GateReport(
        blockers=blockers,
        warnings=warnings,
        order_value=round(order_value, 2),
        reference_price=reference,
    )
