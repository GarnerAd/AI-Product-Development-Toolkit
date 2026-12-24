"""Options market data: option chains and snapshots from Alpaca's data API.

Real option chains are fetched from Alpaca's `/v1beta1/options/snapshots`
endpoint, which returns every active contract for an underlying with bid/ask,
last trade and daily bars. The OCC symbol (`SPY261223C00550000`) is parsed to
recover the underlying, expiry, right and strike, so no separate contracts
listing endpoint is needed (Alpaca's data API doesn't expose one).

This module is read-only market data; options order placement is not wired yet.
Both venues are in fact entitled (options_trading_level=3 on /v2/account when
each host is asked with its own key pair — mixing a live key with the paper host
answers 401 and once looked like "no options entitlement"), so execution can be
added through the same Risk gate that already guards equities and crypto.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import httpx

from ...config import get_settings
from .cache import TTLCache

logger = logging.getLogger(__name__)

OCC_RE = re.compile(r"^([A-Z]{1,5})(\d{6})([CP])(\d{8})$")
OPTIONS_SNAPSHOTS_URL = "https://data.alpaca.markets/v1beta1/options/snapshots"
OPTIONS_TTL = 60.0  # option chains move fast; cache briefly
OPTIONS_PAGE_LIMIT = 50  # Alpaca caps snapshot pages at 50
MAX_OPTION_PAGES = 10
_cache = TTLCache(default_ttl=OPTIONS_TTL)


@dataclass(frozen=True)
class OptionContract:
    """A single option contract parsed from an OCC symbol."""

    symbol: str       # OCC symbol, e.g. "SPY261223C00550000"
    underlying: str   # e.g. "SPY"
    expiry: str       # ISO date, e.g. "2026-12-23"
    right: str        # "call" or "put"
    strike: float     # e.g. 550.0
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    bid_size: int | None = None
    ask_size: int | None = None
    volume: int | None = None


def _parse_occc(symbol: str) -> OptionContract | None:
    """Parse an OCC option symbol into its components.

    Format: `<UNDERLYING><YYMMDD><C|P><STRIKE8>` where strike is 8 digits with
    an implied 3-decimal place (``00550000`` → 550.0).
    """
    m = OCC_RE.match(symbol.strip().upper())
    if not m:
        return None
    underlying, yyMMdd, right, strike_digits = m.groups()
    try:
        expiry = f"20{yyMMdd[0:2]}-{yyMMdd[2:4]}-{yyMMdd[4:6]}"
        strike = int(strike_digits) / 1000.0
    except ValueError:
        return None
    return OptionContract(
        symbol=symbol,
        underlying=underlying,
        expiry=expiry,
        right="call" if right == "C" else "put",
        strike=strike,
    )


def _headers() -> dict:
    settings = get_settings()
    return {
        "APCA-API-KEY-ID": settings.alpaca_api_key.strip(),
        "APCA-API-SECRET-KEY": settings.alpaca_secret_key.strip(),
    }


def option_chain(underlying: str) -> list[OptionContract]:
    """All active option contracts for an underlying, with live quotes.

    Results are cached for ``OPTIONS_TTL`` seconds. Returns an empty list when
    the data feed is unreachable or the underlying has no options — never
    raises, so the UI never dies on a throttled day.
    """
    underlying = underlying.strip().upper()
    cached = _cache.get(underlying)
    if cached is not None:
        return cached

    try:
        token: str | None = None
        snapshots: dict = {}
        for _ in range(MAX_OPTION_PAGES):
            page_params = {"limit": OPTIONS_PAGE_LIMIT, "feed": "indicative"}
            if token:
                page_params["page_token"] = token
            resp = httpx.get(
                f"{OPTIONS_SNAPSHOTS_URL}/{underlying}",
                params=page_params,
                headers=_headers(),
                timeout=15.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            page_snaps = payload.get("snapshots") or {}
            snapshots.update(page_snaps)
            token = payload.get("next_page_token")
            if not token:
                break
    except Exception as exc:  # noqa: BLE001 — a data outage must not kill the screen
        logger.warning("options chain unavailable for %s: %s", underlying, exc)
        _cache.set(underlying, [])
        return []

    contracts: list[OptionContract] = []
    for symbol, snap in snapshots.items():
        parsed = _parse_occc(symbol)
        if parsed is None or parsed.underlying != underlying:
            continue
        quote = snap.get("latestQuote") or {}
        trade = snap.get("latestTrade") or {}
        daily = snap.get("dailyBar") or {}
        contracts.append(
            OptionContract(
                symbol=parsed.symbol,
                underlying=parsed.underlying,
                expiry=parsed.expiry,
                right=parsed.right,
                strike=parsed.strike,
                bid=quote.get("bp"),
                ask=quote.get("ap"),
                last=trade.get("p"),
                bid_size=quote.get("bs"),
                ask_size=quote.get("as"),
                volume=daily.get("v"),
            )
        )

    contracts.sort(key=lambda c: (c.expiry, c.right, c.strike))
    _cache.set(underlying, contracts)
    return contracts


def option_chain_by_expiry(underlying: str) -> dict[str, dict[str, list[dict]]]:
    """Chain grouped by expiry → right → list of contract dicts, for the UI."""
    out: dict[str, dict[str, list[dict]]] = {}
    for c in option_chain(underlying):
        by_right = out.setdefault(c.expiry, {"call": [], "put": []})
        by_right[c.right].append(
            {
                "symbol": c.symbol,
                "strike": c.strike,
                "bid": c.bid,
                "ask": c.ask,
                "last": c.last,
                "bid_size": c.bid_size,
                "ask_size": c.ask_size,
                "volume": c.volume,
                "mid": round((c.bid + c.ask) / 2, 4)
                if c.bid is not None and c.ask is not None
                else None,
            }
        )
    return out
