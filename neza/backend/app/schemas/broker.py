"""Read models for the broker book shown on the terminal.

These combine the broker's REST truth (positions, cash, orders) with the live
price cache so the UI can mark positions to market between the broker's own
account polls. Nothing here writes to the broker.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PositionView(BaseModel):
    """A held position marked to the freshest price available.

    `price_source` distinguishes a genuinely streamed last trade ("live") from
    a price derived out of the broker's own valuation ("broker"), so the UI
    never implies liveness it does not have.
    """

    symbol: str
    quantity: float
    avg_entry_price: float
    last_price: float
    market_value: float
    unrealized_pl: float
    unrealized_pl_pct: float
    day_change_pct: float | None = None
    price_source: str = "broker"
    asset_class: str | None = None


class AccountView(BaseModel):
    """Account state plus day P/L.

    `equity` is marked to market (`source == "mtm"`) only when every position
    has a live print; otherwise the broker's own equity is passed through
    unchanged and `source` says so.
    """

    equity: float
    cash: float
    buying_power: float
    last_equity: float | None = None
    day_pl: float | None = None
    day_pl_pct: float | None = None
    positions_value: float = 0.0
    currency: str = "USD"
    crypto_status: str | None = None
    mode: str = "paper"
    broker: str = "paper"
    connected: bool = False
    source: str = "broker"
    as_of: float = 0.0


class OrderRequest(BaseModel):
    """A manual order from the ticket. Never trusted on its own: it is gated."""

    symbol: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0)
    order_type: Literal["market", "limit"] = "market"
    limit_price: float | None = None
    time_in_force: Literal["day", "gtc"] = "day"
    stop_loss: float | None = None
    # Set only after the caller has seen the warnings and chosen to proceed.
    override: bool = False


class CloseRequest(BaseModel):
    """Which position to flatten.

    A body rather than a path segment because a crypto pair carries a slash:
    the ASGI server decodes `%2F` before routing, so `DOGE/USD` — and even its
    escaped form — cannot match a `{symbol}` segment. Either convention is
    accepted here; the route matches on the bare symbol.
    """

    symbol: str


class GateReport(BaseModel):
    """What the gate found. `blockers` cannot be overridden; `warnings` can."""

    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    order_value: float = 0.0
    reference_price: float | None = None


class FillView(BaseModel):
    order_id: str
    symbol: str
    side: str
    quantity: float
    fill_price: float
    status: str
    reason: str | None = None


class OrderOutcome(BaseModel):
    # blocked | needs_confirmation | submitted
    status: str
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    overridden: bool = False
    mode: str = "paper"
    order_value: float = 0.0
    fill: FillView | None = None


class OrderView(BaseModel):
    """One historical order as the broker recorded it."""

    id: str
    symbol: str
    side: str
    quantity: float
    filled_quantity: float = 0.0
    type: str = "market"
    time_in_force: str = "day"
    status: str
    filled_avg_price: float | None = None
    submitted_at: str | None = None
    filled_at: str | None = None
    source: str = "alpaca"
