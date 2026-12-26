"""The risk gate for long-premium option ideas.

An option is a different instrument, not a different price: the share screens
(penny floor, share volume) and the notional caps measure the wrong quantity
for a contract. These tests pin the option path down on its own terms — premium
in dollars, size in whole contracts — and pin the fail-closed behaviour of every
piece of evidence it needs.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.risk import RiskAgent
from app.schemas.agent import OptionSpec, Position, RiskContext, RiskLimits, Side, TradeDecision

CONTRACT = "AAPL261218C00200000"


def limits(**overrides) -> RiskLimits:
    base = dict(options_enabled=True)
    base.update(overrides)
    return RiskLimits(**base)


def gate(**overrides) -> RiskAgent:
    return RiskAgent(limits=limits(**overrides))


def ctx(**overrides) -> RiskContext:
    base = dict(
        nav=100_000.0,
        positions=[],
        daily_pnl=0.0,
        drawdown=0.0,
        trades_today=0,
        market_open=True,
        # An OCC symbol is never in the quote table, so the orchestrator hands
        # risk nothing for volume and the debit as the last price. Both screens
        # have to be off the option path or every option would be refused.
        avg_volume=0,
        last_price=500.0,
        cash=100_000.0,
    )
    base.update(overrides)
    return RiskContext(**base)


def spec(**overrides) -> OptionSpec:
    base = dict(
        underlying="AAPL",
        contract=CONTRACT,
        expiry="2026-12-18",
        right="call",
        strike=200.0,
        mid=5.0,
        cost=500.0,
        delta=0.35,
        delta_source="vendor",
        spread_pct=0.02,
        open_interest=1200,
        dte=21,
    )
    base.update(overrides)
    return OptionSpec(**base)


def idea(**overrides) -> TradeDecision:
    base = dict(
        symbol=CONTRACT,
        sector="Technology",
        strategy_id="momentum",
        side=Side.BUY,
        quantity=2,
        price=500.0,
        stop_loss=250.0,
        target=1000.0,
        confidence=0.8,
        rationale="long call on the breakout",
        risk_per_unit=250.0,
        instrument="option",
        option=spec(),
    )
    base.update(overrides)
    return TradeDecision(**base)


def reason(result) -> str:
    return " ".join(result.reasons)


# --- the happy path ---------------------------------------------------------

def test_a_sized_contract_is_approved_and_travels_with_its_selection():
    agent = gate()
    result = agent.check(idea(), ctx())
    assert result.approved, result.reasons
    assert result.quantity == 2
    # Execution has to know it is sending an OCC limit rather than a share
    # order with bracket legs: the instrument and the selection ride along.
    assert result.instrument == "option"
    assert result.option is not None
    assert result.option.contract == CONTRACT
    assert result.option.delta_source == "vendor"


def test_a_cheap_premium_is_not_a_penny_stock():
    # $0.60 a share is an ordinary option and a refused equity: the listing
    # price floor is about shares and must not reach a contract.
    agent = gate()
    result = agent.check(idea(price=60.0, option=spec(mid=0.6, cost=60.0), stop_loss=30.0, quantity=1), ctx())
    assert result.approved, result.reasons


def test_the_underlying_share_volume_is_not_the_contracts_liquidity():
    # avg_volume 0 (an OCC symbol has no quote row) and a $0.50 last price: the
    # equity screens would refuse both, the option path must not.
    agent = gate()
    result = agent.check(idea(), ctx(avg_volume=0, last_price=0.5))
    assert result.approved, result.reasons


# --- the switch, and fail-closed on everything the gate needs ---------------

def test_options_are_refused_when_the_limits_have_not_armed_them():
    # The deployment flag can arm the code path; the gate has the last word.
    result = gate(options_enabled=False).check(idea(), ctx())
    assert not result.approved
    assert "disabled" in reason(result)


def test_a_decision_without_its_selection_is_refused():
    result = gate().check(idea(option=None), ctx())
    assert not result.approved
    assert "no contract selection" in reason(result)


def test_a_symbol_that_is_not_the_selected_contract_is_refused():
    result = gate().check(idea(symbol="AAPL"), ctx())
    assert not result.approved
    assert "OCC contract" in reason(result)


def test_short_premium_is_refused():
    result = gate().check(idea(side=Side.SELL), ctx())
    assert not result.approved
    assert "long-premium" in reason(result)


def test_a_price_that_is_not_the_selected_debit_is_refused():
    # The size was derived from the debit; a stale price makes every R
    # multiple downstream wrong, so the two have to agree.
    result = gate().check(idea(price=480.0), ctx())
    assert not result.approved
    assert "debit" in reason(result)


def test_a_selection_that_has_run_inside_the_dte_window_is_refused():
    result = gate().check(idea(option=spec(dte=3)), ctx())
    assert not result.approved
    assert "to expiry" in reason(result)


def test_a_fractional_contract_is_refused():
    result = gate().check(idea(quantity=1.5), ctx())
    assert not result.approved
    assert "whole number of contracts" in reason(result)


def test_a_missing_premium_stop_is_refused():
    result = gate().check(idea(stop_loss=None), ctx())
    assert not result.approved
    assert "premium stop" in reason(result)


def test_a_premium_stop_above_the_debit_is_refused():
    # A stop above entry would exit the position the moment it opened.
    result = gate().check(idea(stop_loss=600.0), ctx())
    assert not result.approved
    assert "below the debit" in reason(result)


# --- the caps, all of which negotiate rather than refuse --------------------

def test_the_contract_cap_names_the_size_that_fits():
    result = gate(max_option_contracts=1).check(idea(quantity=4), ctx())
    assert not result.approved
    assert result.details["negotiable"] is True
    assert result.details["max_quantity"] == 1.0


def test_the_premium_cap_names_the_size_that_fits():
    # 2% of $100k = $2,000; at $1,200 a contract one fits.
    result = gate().check(idea(price=1200.0, option=spec(mid=12.0, cost=1200.0), quantity=2, stop_loss=600.0, target=2400.0), ctx())
    assert not result.approved
    assert "premium" in reason(result)
    assert result.details["max_quantity"] == 1.0


def test_premium_already_held_leaves_only_the_room_that_is_left():
    # A position's price is the per-share premium: 4 × $23.75 × 100 = $9,500 of
    # the $10,000 book cap → $500 of room: one contract.
    held = Position(symbol="MSFT261218P00400000", sector="Technology", quantity=4, price=23.75)
    result = gate().check(idea(), ctx(positions=[held]))
    assert not result.approved
    assert "exposure" in reason(result)
    assert result.details["max_quantity"] == 1.0


def test_exposure_at_the_cap_refuses_outright():
    held = Position(symbol="MSFT261218P00400000", sector="Technology", quantity=4, price=25.0)
    result = gate().check(idea(), ctx(positions=[held]))
    assert not result.approved
    assert "already at" in reason(result)


def test_a_share_position_is_not_option_exposure():
    # A $9,500 equity holding is not premium and must not eat the option book.
    stock = Position(symbol="MSFT", sector="Technology", quantity=95, price=100.0)
    result = gate().check(idea(), ctx(positions=[stock]))
    assert result.approved, result.reasons


def test_buying_power_negotiates_the_contract_count():
    result = gate().check(idea(), ctx(cash=600.0))
    assert not result.approved
    assert "buying power" in reason(result)
    assert result.details["max_quantity"] == 1.0


def test_a_debit_below_the_venue_minimum_is_refused():
    # $0.05 a share is a $5 debit: the broker would answer it with a refusal,
    # so approving it would only be a rejection one step later.
    result = gate().check(
        idea(price=5.0, option=spec(mid=0.05, cost=5.0), quantity=1, stop_loss=2.5, target=10.0),
        ctx(),
    )
    assert not result.approved
    assert "minimum order" in reason(result)


def test_the_daily_trade_cap_still_applies_to_options():
    result = gate(max_trades_per_day=3).check(idea(), ctx(trades_today=3))
    assert not result.approved
    assert "max trades per day" in reason(result)


def test_a_halted_account_cannot_buy_options_either():
    # The kill switch is about the account, not the instrument.
    result = gate().check(idea(), ctx(daily_pnl=-5_000.0))
    assert not result.approved
    assert result.halt_trading is True
    assert result.halt_reason == "daily_loss"


def _env_file_value(key: str) -> str | None:
    """The value `key` holds in the `.env` Settings reads, or None if unset."""
    from app.config import Settings

    path = Path(Settings.model_config["env_file"])
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        if name.strip() == key:
            return value.strip().strip("\"'")
    return None


def test_the_premium_cap_is_the_environments_number_not_a_literal(monkeypatch):
    # A per-idea budget is a share of NAV, so the schema default (2%) is below
    # the price of any listed contract on a small account. Moving the cap is an
    # .env edit: the gate the loop builds must read it.
    from app.config import Settings, get_settings
    from app.schemas.agent import DEFAULT_OPTION_PREMIUM_PCT

    monkeypatch.setenv("OPTIONS_MAX_PREMIUM_PCT", "0.075")
    get_settings.cache_clear()
    try:
        assert RiskAgent().limits.max_option_premium_pct == 0.075
    finally:
        monkeypatch.delenv("OPTIONS_MAX_PREMIUM_PCT")
        get_settings.cache_clear()

    # With the process variable cleared the number comes from `neza/.env` — the
    # file the setting is documented to live in — so the check is against what
    # that file sets, not a literal. A checkout whose `.env` moves the cap must
    # see it in the gate; one that leaves it out falls back to the default.
    from_file = _env_file_value("OPTIONS_MAX_PREMIUM_PCT")
    expected = float(from_file) if from_file else DEFAULT_OPTION_PREMIUM_PCT
    assert RiskAgent().limits.max_option_premium_pct == expected

    # No env file at all: the schema default is what is left.
    assert Settings(_env_file=None).options_max_premium_pct == DEFAULT_OPTION_PREMIUM_PCT


def test_a_moved_cap_lets_a_cheap_contract_through_that_two_percent_could_not():
    # $50 of debit on an $888 account: 2% of NAV is $17.76, so the default cap
    # refuses it outright and cannot negotiate a size either. At 7.5% the same
    # contract is one contract of room.
    nav = 888.24
    small = idea(
        price=50.0,
        option=spec(mid=0.5, cost=50.0),
        quantity=1,
        stop_loss=25.0,
        target=100.0,
    )

    refused = gate().check(small, ctx(nav=nav, cash=nav))
    assert not refused.approved
    assert "2.0% of NAV" in reason(refused)
    assert refused.details["negotiable"] is False

    allowed = gate(max_option_premium_pct=0.075).check(small, ctx(nav=nav, cash=nav))
    assert allowed.approved, allowed.reasons
    assert allowed.quantity == 1


def test_the_exposure_cap_moves_with_the_environment_too(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("OPTIONS_MAX_EXPOSURE_PCT", "0.25")
    get_settings.cache_clear()
    try:
        assert RiskAgent().limits.max_options_exposure_pct == 0.25
    finally:
        monkeypatch.delenv("OPTIONS_MAX_EXPOSURE_PCT")
        get_settings.cache_clear()


def test_an_equity_decision_is_untouched_by_the_option_path():
    # The same idea as a share: the option gate must not leak into it.
    equity = TradeDecision(
        symbol="AAPL",
        sector="Technology",
        side=Side.BUY,
        quantity=50,
        price=200.0,
        stop_loss=190.0,
        target=220.0,
        confidence=0.8,
        rationale="test",
    )
    result = gate().check(equity, ctx(avg_volume=5_000_000, last_price=200.0))
    assert result.approved, result.reasons
    assert result.instrument == "equity"
    assert result.option is None

