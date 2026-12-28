"""Portfolio service: assemble the full PORT payload.

The VaR / greeks / stress / Brinson blocks describe the fixed demo book in
`definitions.py`: they need a portfolio with enough shape to be worth
measuring, and a few hundred dollars across three positions is not. The live
broker book is served separately by `live_attribution()`.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from . import stress
from .attribution import brinson_fachler
from .blackscholes import greeks
from .definitions import HOLDINGS, NAV, OPTIONS, RISK_FREE, SLEEVES, SPOT
from .returns import generate_returns
from .var import kupiec, portfolio_returns, var_methods

logger = logging.getLogger(__name__)

_cache: dict = {}


def _get_returns() -> pd.DataFrame:
    if "returns" not in _cache:
        _cache["returns"] = generate_returns()
    return _cache["returns"]


def _aggregate_greeks() -> dict:
    delta = gamma = vega = theta = 0.0
    for option in OPTIONS:
        g = greeks(option.kind, SPOT["SPY"], option.strike, option.tenor_days / 365.0, RISK_FREE, option.implied_vol)
        multiplier = option.side * option.contracts * 100.0
        delta += multiplier * g["delta"]
        gamma += multiplier * g["gamma"]
        vega += multiplier * g["vega"]
        theta += multiplier * g["theta"]
    return {"delta": round(delta, 3), "gamma": round(gamma, 3), "vega": round(vega, 3), "theta": round(theta, 3)}


def _option_delta_exposure() -> float:
    total = 0.0
    for option in OPTIONS:
        g = greeks(option.kind, SPOT["SPY"], option.strike, option.tenor_days / 365.0, RISK_FREE, option.implied_vol)
        total += option.side * option.contracts * 100.0 * g["delta"] * SPOT["SPY"]
    return total


def overview() -> dict:
    returns = _get_returns()
    symbols = [h.symbol for h in HOLDINGS]
    positions = {h.symbol: h.market_value for h in HOLDINGS}

    last_rets = returns[symbols].iloc[-1]
    day_pnl = float(sum(positions[s] * last_rets[s] for s in symbols))
    option_delta = _option_delta_exposure()

    net_exposure_usd = sum(positions.values()) + option_delta
    gross_exposure = sum(abs(v) for v in positions.values()) + abs(option_delta)

    # Risk zone from realized portfolio volatility and max drawdown.
    pr = portfolio_returns(returns)
    equity = np.cumprod(1.0 + pr)
    max_dd = float((equity / np.maximum.accumulate(equity) - 1.0).min())
    ann_vol = float(pr.std(ddof=1) * np.sqrt(252))

    if ann_vol < 0.12 and max_dd > -0.10:
        zone, label = "green", "Normal risk"
    elif ann_vol < 0.20 and max_dd > -0.20:
        zone, label = "amber", "Elevated risk"
    else:
        zone, label = "red", "High risk"

    sleeves_map = {s: 0.0 for s in SLEEVES}
    for h in HOLDINGS:
        sleeves_map[h.sleeve] += h.market_value
    sleeves_map["Hedges"] += option_delta

    summary = {
        "nav": NAV,
        "day_pnl": round(day_pnl, 2),
        "day_pnl_pct": round(day_pnl / NAV, 4),
        "net_exposure": round(net_exposure_usd, 2),
        "net_exposure_pct": round(net_exposure_usd / NAV, 4),
        "gross_exposure_pct": round(gross_exposure / NAV, 4),
        "cash": round(NAV - net_exposure_usd, 2),
        "risk_zone": zone,
        "risk_zone_label": label,
    }

    sleeves = [
        {"sleeve": s, "market_value": round(sleeves_map[s], 2), "weight": round(sleeves_map[s] / NAV, 4)}
        for s in SLEEVES
    ]

    return {
        "summary": summary,
        "sleeves": sleeves,
        "attribution": brinson_fachler(returns),
        "greeks": _aggregate_greeks(),
        "var": {"nav": NAV, "methods": var_methods(returns), "kupiec": kupiec(pr)},
        "stress": stress.evaluate(),
    }


def _sleeve_of(symbol: str, asset_class: str | None = None) -> str:
    """Coarse sleeve for a real holding.

    A linear equity/crypto book can only ever land in these two buckets: the
    demo sleeves (Rates, Commodities, Hedges) come from instruments the live
    account does not hold.

    Alpaca reports crypto positions without the slash ("ETHUSD"), so the
    broker's own `asset_class` is authoritative; the symbol is only a fallback
    for brokers that do not supply it.
    """
    if (asset_class or "").lower() == "crypto" or "/" in symbol:
        return "Crypto"
    return "Equities"


def _demo_attribution() -> dict:
    """The demo decomposition, for when the broker cannot be reached."""
    attribution = brinson_fachler(_get_returns())
    return {
        "source": "demo",
        "nav": NAV,
        "holdings": [
            {
                "symbol": item["symbol"],
                "sleeve": next((h.sleeve for h in HOLDINGS if h.symbol == item["symbol"]), "Equities"),
                "weight": round(
                    next((h.market_value for h in HOLDINGS if h.symbol == item["symbol"]), 0.0)
                    / NAV,
                    4,
                ),
                "market_value": next(
                    (h.market_value for h in HOLDINGS if h.symbol == item["symbol"]), 0.0
                ),
                "pl": 0.0,
                "pl_bps": item["total_bps"],
            }
            for item in attribution
        ],
        "sleeves": [
            {
                "sleeve": sleeve,
                "value": round(sum(h.market_value for h in HOLDINGS if h.sleeve == sleeve), 2),
                "weight": round(
                    sum(h.market_value for h in HOLDINGS if h.sleeve == sleeve) / NAV, 4
                ),
            }
            for sleeve in SLEEVES
        ],
    }


def live_attribution() -> dict:
    """Attribution for the real broker book.

    The demo decomposition is Brinson–Fachler against policy weights. The live
    account has no policy, so manufacturing one would be inventing the answer;
    this reports each holding's actual contribution to P&L in basis points of
    NAV instead, plus sleeve weights. Honest at any book size.
    """
    from .. import broker_book
    from ...brokers.base import BrokerUnavailable

    try:
        book = broker_book.snapshot()
    except BrokerUnavailable:
        logger.info("broker unavailable; falling back to the demo attribution")
        return _demo_attribution()

    account = book["account"]
    nav = account.equity or 0.0
    holdings = []
    # `owned`: the weights describe the account, so a holding whose exit is
    # resting at the venue still weighs until the cash actually moves.
    for position in book["owned"]:
        weight = position.market_value / nav if nav else 0.0
        pl_bps = (position.unrealized_pl / nav * 10_000.0) if nav else 0.0
        holdings.append(
            {
                "symbol": position.symbol,
                "sleeve": _sleeve_of(position.symbol, position.asset_class),
                "market_value": round(position.market_value, 2),
                "weight": round(weight, 4),
                "pl": round(position.unrealized_pl, 2),
                "pl_bps": round(pl_bps, 1),
            }
        )
    holdings.sort(key=lambda row: -abs(row["market_value"]))

    sleeves: dict[str, float] = {}
    for row in holdings:
        sleeves[row["sleeve"]] = sleeves.get(row["sleeve"], 0.0) + row["market_value"]

    return {
        "source": "broker",
        "nav": round(nav, 2),
        "cash": round(account.cash, 2),
        "holdings": holdings,
        "sleeves": [
            {
                "sleeve": sleeve,
                "value": round(value, 2),
                "weight": round(value / nav if nav else 0.0, 4),
            }
            for sleeve, value in sorted(sleeves.items(), key=lambda item: -abs(item[1]))
        ],
    }