"""Contract selection: liquidity, spread, delta and the model-greek fallback."""
from __future__ import annotations

import datetime as dt

import pytest

from app.services.market_data import options
from app.services.market_data.options import OptionContract
from app.services.market_data.options_select import select

TODAY = dt.date(2026, 12, 1)


def _listing(
    strike: float,
    *,
    right: str = "call",
    expiry: str = "2026-12-24",
    open_interest: int | None = 500,
    tradable: bool = True,
) -> OptionContract:
    """A catalogue row: existence, deliverability and open interest only."""
    flag = "C" if right == "call" else "P"
    symbol = f"XYZ{expiry[2:4]}{expiry[5:7]}{expiry[8:10]}{flag}{int(strike * 1000):08d}"
    return OptionContract(
        symbol=symbol,
        underlying="XYZ",
        expiry=expiry,
        right=right,
        strike=strike,
        open_interest=open_interest,
        tradable=tradable,
    )


def _quote(
    listing: OptionContract,
    bid: float | None,
    ask: float | None,
    *,
    delta: float | None = None,
) -> OptionContract:
    """The same contract as the snapshot feed reports it: prices and greeks."""
    return OptionContract(
        symbol=listing.symbol,
        underlying=listing.underlying,
        expiry=listing.expiry,
        right=listing.right,
        strike=listing.strike,
        bid=bid,
        ask=ask,
        delta=delta,
    )


@pytest.fixture
def feed(monkeypatch: pytest.MonkeyPatch):
    """Install a canned catalogue/quotes pair and return a setter for it."""
    state: dict[str, list[OptionContract]] = {"listings": [], "quotes": []}

    def _contracts_for(underlying: str, **_kwargs) -> list[OptionContract]:
        return list(state["listings"])

    def _quotes_for_expiry(underlying: str, expiry: str) -> list[OptionContract]:
        return [q for q in state["quotes"] if q.expiry == expiry]

    monkeypatch.setattr(options, "contracts_for", _contracts_for)
    monkeypatch.setattr(options, "quotes_for_expiry", _quotes_for_expiry)

    def _set(listings: list[OptionContract], quotes: list[OptionContract]) -> None:
        state["listings"] = listings
        state["quotes"] = quotes

    return _set


def test_selects_the_strike_nearest_the_target_delta(feed) -> None:
    """Three quotable strikes, vendor greeks: the 0.35 delta wins, not the cheapest."""
    listings = [_listing(95.0), _listing(100.0), _listing(110.0)]
    quotes = [
        _quote(listings[0], 8.00, 8.20, delta=0.55),
        _quote(listings[1], 4.90, 5.10, delta=0.36),
        _quote(listings[2], 1.90, 2.10, delta=0.22),
    ]
    feed(listings, quotes)

    chosen = select("XYZ", spot=100.0, right="call", vol=0.30, today=TODAY)

    assert chosen is not None
    assert chosen.strike == 100.0
    assert chosen.delta == pytest.approx(0.36)
    assert chosen.delta_source == "vendor"
    assert chosen.mid == pytest.approx(5.0)
    assert chosen.cost == pytest.approx(500.0)   # premium × 100
    assert chosen.dte == 23
    assert chosen.contract == listings[1].symbol


def test_missing_vendor_greek_falls_back_to_the_model(feed) -> None:
    """The indicative feed skips greeks; the model fills in and says so."""
    listings = [_listing(100.0)]
    quotes = [_quote(listings[0], 4.90, 5.10, delta=None)]
    feed(listings, quotes)

    chosen = select("XYZ", spot=100.0, right="call", vol=0.30, today=TODAY)

    assert chosen is not None
    assert chosen.delta_source == "model"
    assert chosen.delta == pytest.approx(0.5, abs=0.15)


def test_no_greek_and_no_vol_skips_the_contract(feed) -> None:
    """With synthetic-only history there is no honest vol, so nothing is guessed."""
    listings = [_listing(100.0)]
    quotes = [_quote(listings[0], 4.90, 5.10, delta=None)]
    feed(listings, quotes)

    assert select("XYZ", spot=100.0, vol=None, today=TODAY) is None


def test_illiquid_spread_and_one_sided_quotes_are_refused(feed) -> None:
    """A contract nobody bids on, or a spread over the cap, is not a market."""
    listings = [_listing(100.0), _listing(105.0), _listing(110.0)]
    quotes = [
        _quote(listings[0], None, 5.10, delta=0.36),          # no bid: no exit
        _quote(listings[1], 2.00, 3.00, delta=0.35),          # 40% spread
        _quote(listings[2], 0.0, 1.00, delta=0.33),           # zero bid
    ]
    feed(listings, quotes)

    assert select("XYZ", spot=100.0, vol=0.30, today=TODAY) is None


def test_open_interest_floor_filters_before_any_quote(feed) -> None:
    listings = [_listing(100.0, open_interest=10)]
    quotes = [_quote(listings[0], 4.90, 5.10, delta=0.36)]
    feed(listings, quotes)

    assert select("XYZ", spot=100.0, vol=0.30, today=TODAY) is None


def test_untradable_contracts_are_ignored(feed) -> None:
    listings = [_listing(100.0, tradable=False)]
    quotes = [_quote(listings[0], 4.90, 5.10, delta=0.36)]
    feed(listings, quotes)

    assert select("XYZ", spot=100.0, vol=0.30, today=TODAY) is None


def test_a_contract_beyond_the_premium_budget_is_not_chosen(feed) -> None:
    """One contract must fit the per-trade budget, or the gate would refuse it."""
    listings = [_listing(50.0), _listing(100.0)]
    quotes = [
        _quote(listings[0], 60.00, 60.20, delta=0.36),   # $6,010 a contract
        _quote(listings[1], 4.90, 5.10, delta=0.35),     # $500 a contract
    ]
    feed(listings, quotes)

    chosen = select("XYZ", spot=100.0, vol=0.30, max_cost=1000.0, today=TODAY)

    assert chosen is not None
    assert chosen.strike == 100.0
    assert chosen.cost <= 1000.0


def test_put_delta_is_reported_negative(feed) -> None:
    """A put's delta carries its sign, so the audit trail cannot read as a call."""
    listings = [_listing(100.0, right="put")]
    quotes = [_quote(listings[0], 4.90, 5.10, delta=0.35)]
    feed(listings, quotes)

    chosen = select("XYZ", spot=100.0, right="put", vol=0.30, today=TODAY)

    assert chosen is not None
    assert chosen.right == "put"
    assert chosen.delta == pytest.approx(-0.35)


def test_the_next_expiry_is_tried_when_the_first_has_no_quotes(feed) -> None:
    """An expiry that is listed but not quoted yet is skipped, not fatal."""
    near = [_listing(100.0, expiry="2026-12-04")]
    later = [_listing(100.0, expiry="2026-12-18")]
    feed(near + later, [_quote(later[0], 4.90, 5.10, delta=0.36)])

    chosen = select("XYZ", spot=100.0, vol=0.30, today=TODAY)

    assert chosen is not None
    assert chosen.expiry == "2026-12-18"


def test_the_holding_period_picks_the_expiry_that_outlives_it(feed) -> None:
    """A 30-day thesis buys a contract that lives past 30 days, not the front week.

    The point of `target_dte`: a 23-DTE contract would be closed by its own
    expiry deadline before the idea had time to resolve, and the 7-DTE one is
    all theta.
    """
    near = [_listing(100.0, expiry="2026-12-08")]      # 7 DTE
    mid = [_listing(100.0, expiry="2026-12-24")]       # 23 DTE
    far = [_listing(100.0, expiry="2027-01-15")]       # 45 DTE
    feed(
        near + mid + far,
        [
            _quote(near[0], 4.90, 5.10, delta=0.36),
            _quote(mid[0], 4.90, 5.10, delta=0.36),
            _quote(far[0], 4.90, 5.10, delta=0.36),
        ],
    )

    chosen = select("XYZ", spot=100.0, vol=0.30, target_dte=30, today=TODAY)

    assert chosen is not None
    assert chosen.expiry == "2027-01-15"
    assert chosen.dte == 45


def test_without_a_holding_period_the_nearest_expiry_still_wins(feed) -> None:
    """No target means the old behaviour: the front expiry that quotes."""
    near = [_listing(100.0, expiry="2026-12-08")]
    far = [_listing(100.0, expiry="2027-01-15")]
    feed(
        near + far,
        [
            _quote(near[0], 4.90, 5.10, delta=0.36),
            _quote(far[0], 4.90, 5.10, delta=0.36),
        ],
    )

    chosen = select("XYZ", spot=100.0, vol=0.30, today=TODAY)

    assert chosen is not None
    assert chosen.expiry == "2026-12-08"


def test_a_tie_between_two_expiries_goes_to_the_longer_one(feed) -> None:
    """23 vs 37 days for a 30-day hold: the one that does not expire mid-thesis."""
    shorter = [_listing(100.0, expiry="2026-12-24")]   # 23 DTE, 7 days short
    longer = [_listing(100.0, expiry="2027-01-07")]    # 37 DTE, 7 days over
    feed(
        shorter + longer,
        [
            _quote(shorter[0], 4.90, 5.10, delta=0.36),
            _quote(longer[0], 4.90, 5.10, delta=0.36),
        ],
    )

    chosen = select("XYZ", spot=100.0, vol=0.30, target_dte=30, today=TODAY)

    assert chosen is not None
    assert chosen.expiry == "2027-01-07"


def test_an_unquoted_target_expiry_falls_back_to_the_nearest_shorter(feed) -> None:
    """The expiry nearest the hold is listed but silent: the next-best is used.

    Falling back to a shorter contract is the honest answer — the idea is still
    worth expressing — and the expiry deadline then bounds it, which the plan's
    `max_hold_days` already accounts for.
    """
    mid = [_listing(100.0, expiry="2026-12-24")]       # 23 DTE
    far = [_listing(100.0, expiry="2027-01-15")]       # 45 DTE, no quotes
    feed(mid + far, [_quote(mid[0], 4.90, 5.10, delta=0.36)])

    chosen = select("XYZ", spot=100.0, vol=0.30, target_dte=30, today=TODAY)

    assert chosen is not None
    assert chosen.expiry == "2026-12-24"


def test_a_target_expiry_beyond_the_budget_falls_back_shorter(feed) -> None:
    """A 45-DTE contract that costs more than the idea may spend is skipped.

    Matching the hold must not override the premium budget: the longer expiry is
    the more expensive one, and the contract still has to fit.
    """
    mid = [_listing(100.0, expiry="2026-12-24")]       # 23 DTE, $500 a contract
    far = [_listing(100.0, expiry="2027-01-15")]       # 45 DTE, $2,000 a contract
    feed(
        mid + far,
        [
            _quote(mid[0], 4.90, 5.10, delta=0.36),
            _quote(far[0], 19.90, 20.10, delta=0.36),
        ],
    )

    chosen = select(
        "XYZ", spot=100.0, vol=0.30, target_dte=30, max_cost=600.0, today=TODAY
    )

    assert chosen is not None
    assert chosen.expiry == "2026-12-24"


def test_an_empty_catalogue_answers_none_without_asking_for_quotes(feed, monkeypatch) -> None:
    calls: list[str] = []

    def _boom(underlying: str, expiry: str):
        calls.append(expiry)
        raise AssertionError("no quote should be requested for an empty catalogue")

    feed([], [])
    monkeypatch.setattr(options, "quotes_for_expiry", _boom)

    assert select("XYZ", spot=100.0, vol=0.30, today=TODAY) is None
    assert calls == []


def test_bad_inputs_answer_none() -> None:
    assert select("XYZ", spot=0.0) is None
    assert select("XYZ", spot=100.0, right="straddle") is None