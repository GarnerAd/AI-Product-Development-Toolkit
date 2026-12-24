"""Broker abstraction and factory.

A broker adapts order placement and position/account access to a backend:
`PaperBroker` (in-process, deterministic) or `AlpacaBroker` (REST). The
factory returns Alpaca when keys are configured, otherwise the paper broker,
so the bot always has somewhere to route orders in PAPER mode.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel

from ..schemas.agent import Fill, Order


class BrokerUnavailable(Exception):
    """Raised when a broker cannot service a request (no key / offline)."""


class BrokerPosition(BaseModel):
    symbol: str
    quantity: float      # signed: negative = short; fractional OK (crypto/partials)
    avg_entry_price: float
    market_value: float
    # Alpaca reports "us_equity" | "crypto". Symbols alone are not enough:
    # a crypto position comes back as "ETHUSD", with no slash to key off.
    asset_class: str | None = None


class BrokerAccount(BaseModel):
    cash: float
    equity: float
    buying_power: float
    # Optional so in-process brokers and older callers keep working unchanged.
    last_equity: float | None = None  # prior close equity, for day P/L
    currency: str = "USD"
    crypto_status: str | None = None  # Alpaca: ACTIVE | NOT_ACTIVE | ...


class BrokerOrder(BaseModel):
    """One order as recorded by the broker (not a local attempt)."""

    id: str
    symbol: str
    side: str
    quantity: float
    filled_quantity: float = 0.0
    type: str = "market"
    time_in_force: str = "day"
    status: str = "unknown"
    filled_avg_price: float | None = None
    submitted_at: str | None = None
    filled_at: str | None = None


_broker: Broker | None = None


class Broker(ABC):
    name: str = "abstract"

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def place_order(self, order: Order) -> Fill: ...

    @abstractmethod
    def get_positions(self) -> list[BrokerPosition]: ...

    @abstractmethod
    def get_account(self) -> BrokerAccount: ...

    @abstractmethod
    def get_orders(self, status: str = "all", limit: int = 50) -> list[BrokerOrder]:
        """Return recorded orders, newest first."""

    @abstractmethod
    def cancel_all_orders(self) -> int: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool:
        """Cancel one resting order. False when it is unknown or already final."""

    def place_protective_stop(
        self, symbol: str, quantity: float, stop_price: float
    ) -> "BrokerOrder | None":
        """Place a resting stop protecting an existing long position.

        Crypto venues accept only simple orders (`order_class` must be empty),
        so a protective stop cannot ride along as an OTO/bracket leg — it has to
        be placed as its own order after the fill.

        Returns None when the broker cannot do this. Callers must treat None as
        "the position is unprotected" and act on it; a silent no-op here would
        quietly break the platform's every-position-has-a-stop invariant.
        """
        return None

    def place_take_profit(
        self, symbol: str, quantity: float, limit_price: float
    ) -> "BrokerOrder | None":
        """Rest a limit sell above a long position to bank the profit.

        Same constraint as the stop: on a venue that only accepts simple orders
        this cannot be a bracket leg, so it is a separate order placed after the
        fill. Returns None when the broker cannot do this — unlike a missing
        stop, a missing target is not a safety failure, so the caller only notes
        it. The position manager still exits at the target level if it is hit
        while watching.
        """
        return None

    @abstractmethod
    def close_all_positions(self) -> int: ...

    def shutdown(self) -> None:
        """Close any held resources (HTTP clients, streams, etc.)."""

    def reconcile(self, expected: dict[str, int]) -> dict:
        """Return per-symbol drift between expected and actual positions."""
        actual = {p.symbol: p.quantity for p in self.get_positions()}
        drift: dict[str, dict] = {}
        for symbol in sorted(set(expected) | set(actual)):
            exp = expected.get(symbol, 0)
            act = actual.get(symbol, 0)
            if exp != act:
                drift[symbol] = {"expected": exp, "actual": act}
        return drift


def get_broker() -> Broker:
    """Return the singleton broker instance (created once per process)."""
    global _broker
    if _broker is None:
        from ..config import get_settings

        settings = get_settings()
        if settings.alpaca_api_key.strip():
            from .alpaca import AlpacaBroker

            _broker = AlpacaBroker(settings)
        else:
            from .paper import PaperBroker

            _broker = PaperBroker()
    return _broker


def shutdown_broker() -> None:
    """Shut down the cached broker and clear the singleton."""
    global _broker
    if _broker is not None:
        _broker.shutdown()
        _broker = None