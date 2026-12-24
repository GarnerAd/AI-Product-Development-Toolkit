"""MonitorAgent — reconciles the live book against the broker after a fill.

The summary is what the dashboard shows after every cycle, so it reports what
the broker actually says: how many orders are working and how far the internal
ledger has drifted from the positions the venue holds. An unreadable broker is
stated plainly rather than reported as "0 orders, no drift".
"""
from __future__ import annotations

from ..brokers import BrokerUnavailable, get_broker
from ..schemas.agent import AgentRole, MonitorSummary, PortfolioSnapshot
from ..services.protection import bare_symbol
from .base import BaseAgent

# Fractional crypto quantities land at 8dp; anything above this is real drift.
_DRIFT_TOLERANCE = 1e-6


class MonitorAgent(BaseAgent):
    role = AgentRole.MONITOR

    def __init__(self, broker=None) -> None:
        super().__init__("MonitorAgent")
        self.broker = broker or get_broker()

    def monitor(self, portfolio: PortfolioSnapshot) -> MonitorSummary:
        notes: list[str] = []
        open_orders = self._open_order_count(notes)
        drift = self._drift(portfolio, notes)
        return MonitorSummary(
            nav=portfolio.nav,
            positions=len(portfolio.positions),
            open_orders=open_orders,
            drift=drift,
            note="; ".join(notes) or "positions reconciled against broker; no drift",
        )

    def _open_order_count(self, notes: list[str]) -> int:
        try:
            return len(self.broker.get_orders(status="open", limit=200))
        except BrokerUnavailable as exc:
            notes.append(f"open orders unavailable ({exc})")
        except Exception:  # noqa: BLE001 — a broker quirk must not crash the loop
            notes.append("open orders could not be read")
        return 0

    def _drift(self, portfolio: PortfolioSnapshot, notes: list[str]) -> float:
        try:
            actual = {bare_symbol(p.symbol): p.quantity for p in self.broker.get_positions()}
        except BrokerUnavailable as exc:
            notes.append(f"broker positions unavailable ({exc}); drift not measured")
            return 0.0
        except Exception:  # noqa: BLE001
            notes.append("broker positions could not be read; drift not measured")
            return 0.0

        expected = {bare_symbol(p.symbol): p.quantity for p in portfolio.positions}
        worst = 0.0
        for symbol in set(expected) | set(actual):
            worst = max(worst, abs(expected.get(symbol, 0.0) - actual.get(symbol, 0.0)))
        if worst > _DRIFT_TOLERANCE:
            notes.append(f"drift {worst:g} between ledger and broker")
        return worst
