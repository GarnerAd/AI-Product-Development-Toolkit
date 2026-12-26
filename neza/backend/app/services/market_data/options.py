"""Options market data: contract listings, chains and snapshots from Alpaca.

Two endpoints, because they answer different questions:

* `/v1beta1/options/snapshots/{underlying}` — quotes for every *active* contract
  (optionally narrowed with `expiration_date`), including the vendor greeks.
* `/v2/options/contracts` — the *catalogue*: which contracts exist, their open
  interest and their deliverable size. Snapshots carry no open interest, and
  without it a contract can be quoted perfectly and still be untradeable.

The OCC symbol (`SPY261223C00550000`) is parsed to recover the underlying,
expiry, right and strike, so a snapshot row is self-describing.

Vendor greeks are partial: on one measured SPY expiry the indicative feed
returned them for 373 of 664 contracts, and the OPRA feed (which has them for
all of it) answers 403 without a signed agreement. Anything that needs a delta
therefore has to be able to fall back to the model in `greeks.py` — and to say
which one it used.

This module is read-only market data. Order placement lives in the broker.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

import httpx

from ...config import get_settings
from ...schemas.agent import CONTRACT_MULTIPLIER, OCC_RE
from .cache import TTLCache

logger = logging.getLogger(__name__)

OPTIONS_SNAPSHOTS_URL = "https://data.alpaca.markets/v1beta1/options/snapshots"
# The contract catalogue is a trading-API endpoint, so it follows the paper/live
# switch: a paper key answers 401 on the live host and vice versa.
OPTIONS_CONTRACTS_PATH = "/v2/options/contracts"
PAPER_TRADING_BASE = "https://paper-api.alpaca.markets"
LIVE_TRADING_BASE = "https://api.alpaca.markets"
OPTIONS_TTL = 60.0  # option chains move fast; cache briefly
# A full chain is ~660 contracts per expiry and Alpaca's page is capped at 1000
# rows. The old 50-row page × 10 pages budget silently truncated any underlying
# with more than 500 contracts — which is every liquid one.
OPTIONS_PAGE_LIMIT = 1000
MAX_OPTION_PAGES = 20
# The catalogue barely moves intraday but the DTE window it is asked for does,
# so its cache is keyed on that window and held a little longer than a quote.
CONTRACTS_TTL = 900.0
_cache = TTLCache(default_ttl=OPTIONS_TTL)


@dataclass(frozen=True)
class OptionContract:
    """A single listed option contract.

    One type for both endpoints: a snapshot row fills the quote fields, a
    catalogue row fills the contract fields, and anything that needs both gets
    them merged on the symbol.
    """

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
    # From the catalogue. Open interest is the only exit that is not the market
    # maker's bid, so it is a selection filter, not a nice-to-have.
    open_interest: int | None = None
    multiplier: float = CONTRACT_MULTIPLIER
    tradable: bool = True
    # From the snapshot, when the feed has them. Absent is normal, not an error.
    delta: float | None = None
    implied_volatility: float | None = None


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


def _trading_base() -> str:
    """The order-entry host for the venue in use — where the catalogue lives."""
    paper = getattr(get_settings(), "alpaca_paper", True)
    return PAPER_TRADING_BASE if paper else LIVE_TRADING_BASE


def _opt_int(value) -> int | None:
    """Alpaca reports counts as strings ("184") and absent ones as null."""
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _opt_float(value) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _contract_from_snapshot(symbol: str, snap: dict) -> OptionContract | None:
    """One snapshot row → an OptionContract with its quote and vendor greeks.

    Returns None for a symbol that is not a parseable OCC option, so a stray
    row cannot poison the chain.
    """
    parsed = _parse_occc(symbol)
    if parsed is None:
        return None
    quote = snap.get("latestQuote") or {}
    trade = snap.get("latestTrade") or {}
    daily = snap.get("dailyBar") or {}
    greeks = snap.get("greeks") or {}
    return OptionContract(
        symbol=parsed.symbol,
        underlying=parsed.underlying,
        expiry=parsed.expiry,
        right=parsed.right,
        strike=parsed.strike,
        bid=_opt_float(quote.get("bp")),
        ask=_opt_float(quote.get("ap")),
        last=_opt_float(trade.get("p")),
        bid_size=_opt_int(quote.get("bs")),
        ask_size=_opt_int(quote.get("as")),
        volume=_opt_int(daily.get("v")),
        # Vendor greeks are present for part of the chain only; absent stays None.
        delta=_opt_float(greeks.get("delta")),
        implied_volatility=_opt_float(snap.get("impliedVolatility")),
    )


def _snapshot_rows(underlying: str, extra: dict | None = None) -> dict[str, dict] | None:
    """Every page of a snapshots response, merged; None when the feed fails."""
    try:
        token: str | None = None
        snapshots: dict = {}
        for _ in range(MAX_OPTION_PAGES):
            params = {"limit": OPTIONS_PAGE_LIMIT, "feed": "indicative"}
            if extra:
                params.update(extra)
            if token:
                params["page_token"] = token
            resp = httpx.get(
                f"{OPTIONS_SNAPSHOTS_URL}/{underlying}",
                params=params,
                headers=_headers(),
                timeout=15.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            snapshots.update(payload.get("snapshots") or {})
            token = payload.get("next_page_token")
            if not token:
                break
    except Exception as exc:  # noqa: BLE001 — a data outage must not kill the screen
        logger.warning("options snapshots unavailable for %s: %s", underlying, exc)
        return None
    return snapshots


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

    snapshots = _snapshot_rows(underlying)
    if snapshots is None:
        _cache.set(underlying, [])
        return []

    contracts: list[OptionContract] = []
    for symbol, snap in snapshots.items():
        contract = _contract_from_snapshot(symbol, snap)
        if contract is None or contract.underlying != underlying:
            continue
        contracts.append(contract)

    contracts.sort(key=lambda c: (c.expiry, c.right, c.strike))
    _cache.set(underlying, contracts)
    return contracts


def quotes_for_expiry(underlying: str, expiry: str) -> list[OptionContract]:
    """Live quotes for one expiry, with the vendor greeks where they exist.

    Narrowing to a single expiry is what makes this cheap enough to call in the
    trading loop: the full chain is ~660 contracts and many pages, one expiry is
    a single request. An expiry date with no listed contracts answers an empty
    list, which is the same answer as a feed outage — both mean "no tradable
    contract", and neither is an exception.
    """
    underlying = underlying.strip().upper()
    key = f"quotes:{underlying}:{expiry}"
    cached = _cache.get(key)
    if cached is not None:
        return cached

    snapshots = _snapshot_rows(underlying, {"expiration_date": expiry})
    contracts: list[OptionContract] = []
    if snapshots:
        for symbol, snap in snapshots.items():
            contract = _contract_from_snapshot(symbol, snap)
            if contract is None or contract.underlying != underlying:
                continue
            if expiry and contract.expiry != expiry:
                continue
            contracts.append(contract)

    contracts.sort(key=lambda c: (c.right, c.strike))
    _cache.set(key, contracts)
    return contracts


def contracts_for(
    underlying: str,
    *,
    dte_min: int = 0,
    dte_max: int = 365,
    right: str | None = None,
    today: dt.date | None = None,
) -> list[OptionContract]:
    """The listed contracts for an underlying inside a DTE window.

    This is the catalogue — existence, deliverability and open interest — not a
    quote. A contract with no open interest reported is kept with
    `open_interest=None` rather than being dropped here: the selector decides
    what a missing number means, and the catalogue should not make that call.

    Returns [] on any failure, like the rest of this module: a listing outage
    means no trade, not a crashed loop.
    """
    underlying = underlying.strip().upper()
    today = today or dt.date.today()
    start = (today + dt.timedelta(days=max(dte_min, 0))).isoformat()
    end = (today + dt.timedelta(days=max(dte_max, 0))).isoformat()
    key = f"contracts:{underlying}:{start}:{end}:{right or '*'}"
    cached = _cache.get(key)
    if cached is not None:
        return cached

    rows: list[dict] = []
    try:
        token: str | None = None
        for _ in range(MAX_OPTION_PAGES):
            params: dict = {
                "underlying_symbols": underlying,
                "expiration_date_gte": start,
                "expiration_date_lte": end,
                "status": "active",
                "limit": OPTIONS_PAGE_LIMIT,
            }
            if right:
                params["type"] = right
            if token:
                params["page_token"] = token
            resp = httpx.get(
                f"{_trading_base()}{OPTIONS_CONTRACTS_PATH}",
                params=params,
                headers=_headers(),
                timeout=20.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            rows.extend(payload.get("option_contracts") or payload.get("contracts") or [])
            token = payload.get("next_page_token")
            if not token:
                break
    except Exception as exc:  # noqa: BLE001 — a listing outage means no trade
        logger.warning("option contracts unavailable for %s: %s", underlying, exc)
        _cache.set(key, [])
        return []

    contracts: list[OptionContract] = []
    for row in rows:
        contract = _contract_from_row(row, underlying)
        if contract is None:
            continue
        dte = (dt.date.fromisoformat(contract.expiry) - today).days
        if dte < dte_min or dte > dte_max:
            continue
        contracts.append(contract)

    contracts.sort(key=lambda c: (c.expiry, c.right, c.strike))
    _cache.set(key, contracts)
    return contracts


def _contract_from_row(row: dict, underlying: str) -> OptionContract | None:
    """One `/v2/options/contracts` row → a catalogue OptionContract."""
    symbol = str(row.get("symbol") or "").strip().upper()
    parsed = _parse_occc(symbol)
    if parsed is None or parsed.underlying != underlying:
        return None
    status = str(row.get("status") or "active").lower()
    # `tradable` is on newer responses; when it is absent the status is the
    # only signal, and anything but "active" is not something to send an order to.
    tradable = row.get("tradable")
    tradable = bool(tradable) if tradable is not None else status == "active"
    if status != "active":
        tradable = False
    size = _opt_float(row.get("size"))
    return OptionContract(
        symbol=parsed.symbol,
        underlying=parsed.underlying,
        expiry=parsed.expiry,
        right=parsed.right,
        strike=parsed.strike,
        open_interest=_opt_int(row.get("open_interest")),
        multiplier=size if size and size > 0 else CONTRACT_MULTIPLIER,
        tradable=tradable,
    )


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
