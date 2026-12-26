"""The decision agent's option expression.

A strategy proposes a *name*; when the deployment has armed options the
decision agent turns that idea into one concrete contract. Two things are easy
to get wrong and are pinned here: the unit the decision is written in (dollars
per contract, never the per-share premium) and the fallback — an idea whose
contract does not qualify still trades its underlying instead of evaporating.
"""
from __future__ import annotations

import pytest

from app.agents.decision import DecisionAgent, OptionMandate
from app.schemas.agent import (
    AnalystReport,
    PortfolioSnapshot,
    Side,
    StrategyProposal,
)
from app.services.market_data.options_select import Selection

CONTRACT = "AAPL261218C00200000"
PUT_CONTRACT = "AAPL261218P00180000"


def _report() -> AnalystReport:
    return AnalystReport(
        regime="trending",
        risk_on=0.5,
        trending=0.6,
        vol_level="moderate",
        sector_strength={},
        watchlist=[],
        rationale="",
    )


def _proposal(**overrides) -> StrategyProposal:
    base = dict(
        strategy_id="momentum_n",
        symbol="AAPL",
        sector="Technology",
        side=Side.BUY,
        entry_rule="",
        exit_rule="",
        params={},
        expected_holding_days=30,
        confidence=0.8,
        backtest_passed=True,
        rationale="",
        instrument="option",
    )
    base.update(overrides)
    return StrategyProposal(**base)


def _selection(**overrides) -> Selection:
    base = dict(
        underlying="AAPL",
        contract=CONTRACT,
        expiry="2026-12-18",
        right="call",
        strike=200.0,
        bid=4.9,
        ask=5.1,
        mid=5.0,        # per-share premium
        cost=500.0,     # dollars per contract: mid × 100
        delta=0.35,
        delta_source="vendor",
        spread_pct=0.04,
        open_interest=1200,
        dte=21,
    )
    base.update(overrides)
    return Selection(**base)


def _mandate(
    selection: Selection | None = None, calls: list | None = None, **kwargs
) -> OptionMandate:
    """A mandate whose selector answers `selection` and records what it was asked."""

    def resolve(
        underlying: str, right: str, spot: float, max_cost: float, target_dte: int | None = None
    ):
        if calls is not None:
            calls.append((underlying, right, spot, max_cost, target_dte))
        return selection

    return OptionMandate(resolve=resolve, **kwargs)


def _decide(mandate: OptionMandate | None, proposal: StrategyProposal | None = None):
    return DecisionAgent().decide(
        _report(),
        [proposal or _proposal()],
        PortfolioSnapshot(nav=100_000.0, positions=[]),
        {"AAPL": 200.0},
        options=mandate,
    )


# --- the expression ---------------------------------------------------------

def test_a_gated_idea_becomes_one_contract_priced_in_debit_dollars():
    calls: list = []
    decision = _decide(_mandate(_selection(), calls))

    assert decision is not None
    assert decision.symbol == CONTRACT
    assert decision.instrument == "option"
    # The decision is written in dollars per contract: the debit, not the $5.00
    # a share the selector quoted. Mixing the two would size a $500 trade as a
    # $5 one and stop out on the first tick.
    assert decision.price == pytest.approx(500.0)
    assert decision.stop_loss == pytest.approx(250.0)   # −50% of the debit
    assert decision.target == pytest.approx(1000.0)     # a double
    assert decision.risk_per_unit == pytest.approx(250.0)
    # $100k × 2% × (0.6 + 0.4 × 0.8) = $1,840 of premium → three $500 debits.
    assert decision.quantity == 3.0
    # Long premium is a buy of the contract whatever the thesis was.
    assert decision.side == Side.BUY
    assert decision.option is not None
    assert decision.option.contract == CONTRACT
    assert decision.option.mid == pytest.approx(5.0)
    assert decision.option.cost == pytest.approx(500.0)
    assert decision.option.dte == 21
    # The selector was asked for the underlying's call, at the idea's spot, with
    # the budget this confidence can spend — never with a bigger one.
    assert calls and calls[0][0] == "AAPL" and calls[0][1] == "call"
    assert calls[0][2] == pytest.approx(200.0)
    assert calls[0][3] == pytest.approx(1840.0)
    # The selector is told how long the idea expects to run, so it can pick an
    # expiry that outlives the thesis instead of the front week.
    assert calls[0][4] == 30
    assert CONTRACT in decision.rationale and "delta" in decision.rationale
    assert "21 DTE (hold 30d)" in decision.rationale


def test_the_mandate_contract_cap_bounds_the_size():
    # Five contracts would fit the premium budget; the mandate says four.
    decision = _decide(_mandate(_selection(cost=200.0, mid=2.0), max_contracts=4))
    assert decision is not None
    assert decision.quantity == 4.0


# --- fallbacks --------------------------------------------------------------

def test_the_underlying_is_still_traded_when_no_contract_qualifies():
    decision = _decide(_mandate(None))
    assert decision is not None
    assert decision.symbol == "AAPL"
    assert decision.instrument == "equity"
    # The idea was gated on the underlying, so it survives the chain being
    # silent — and the rationale says which way it was meant to be expressed.
    assert "no qualifying call contract" in decision.rationale


def test_a_chain_outage_is_not_a_lost_idea():
    def broken(
        underlying: str, right: str, spot: float, max_cost: float, target_dte: int | None = None
    ):
        raise RuntimeError("chain unavailable")

    decision = _decide(OptionMandate(resolve=broken))
    assert decision is not None
    assert decision.symbol == "AAPL"
    assert decision.instrument == "equity"


def test_without_a_mandate_the_idea_stays_in_its_underlying():
    # Options off is the default deployment: a proposal that asks for a
    # contract must not get one.
    decision = _decide(None)
    assert decision is not None
    assert decision.symbol == "AAPL"
    assert decision.instrument == "equity"
    assert decision.option is None


def test_a_strategy_that_did_not_opt_in_is_never_expressed_in_options():
    calls: list = []
    decision = _decide(_mandate(_selection(), calls), _proposal(instrument="equity"))
    assert decision is not None
    assert decision.symbol == "AAPL"
    assert calls == []      # the chain was never even asked


# --- which right ------------------------------------------------------------

def test_a_strategy_preference_for_puts_is_honoured():
    calls: list = []
    selection = _selection(contract=PUT_CONTRACT, right="put")
    decision = _decide(_mandate(selection, calls), _proposal(option_right="put"))
    assert decision is not None
    assert decision.symbol == PUT_CONTRACT
    assert calls[0][1] == "put"
    assert decision.option is not None and decision.option.right == "put"


def test_a_buy_idea_mirrors_into_a_call_by_default():
    calls: list = []
    _decide(_mandate(_selection(), calls), _proposal(option_right=None))
    assert calls[0][1] == "call"


def test_nonsense_in_the_preference_falls_back_to_the_mirror():
    calls: list = []
    _decide(_mandate(_selection(), calls), _proposal(option_right="straddle"))
    assert calls[0][1] == "call"


# --- the lane ---------------------------------------------------------------
#
# Confidence ranks ideas as *share* trades, and the rule that wins this tape is
# a 5-day RSI reversal — an idea that never asks for a contract. Ranked on that
# number alone an option idea is always the runner-up, so the option path was
# armed and never used: 60 of 828 recorded cycles carried a gated option
# proposal and in all 60 it ranked fourth of eight. These tests pin the lane
# that fixed it.


def _share_idea(**overrides) -> StrategyProposal:
    """The kind of idea that used to starve the option one: a higher-confidence
    share trade from the fast rule that cannot ask for a contract."""
    base = dict(
        symbol="SPY",
        sector="Indices",
        strategy_id="rsi2_trend_reversal",
        expected_holding_days=5,
        confidence=0.53,
        instrument="equity",
    )
    base.update(overrides)
    return _proposal(**base)


def _two_way(mandate: OptionMandate | None, market_open: bool = True):
    """A higher-confidence share idea (SPY) and a lower-confidence option idea (AAPL)."""
    return DecisionAgent().decide(
        _report(),
        [_share_idea(), _proposal(symbol="AAPL", confidence=0.47)],
        PortfolioSnapshot(nav=100_000.0, positions=[]),
        {"SPY": 740.0, "AAPL": 200.0},
        market_open=market_open,
        options=mandate,
    )


def test_an_option_idea_is_expressed_instead_of_losing_to_a_higher_confidence_share_idea():
    calls: list = []
    decision = _two_way(_mandate(_selection(), calls))

    assert decision is not None
    assert decision.symbol == CONTRACT      # the contract, not SPY in shares
    assert decision.instrument == "option"
    # The share idea's chain was never consulted: the lane spent its one lookup
    # on the idea that asked for a contract.
    assert [c[0] for c in calls] == ["AAPL"]
    # The budget is the option idea's own (conf 0.47), not the share pick's.
    assert calls[0][3] == pytest.approx(100_000.0 * 0.02 * (0.6 + 0.4 * 0.47))
    # And the rationale says which way the cycle was decided, so the trail does
    # not read as a straight confidence ranking.
    assert "option lane: AAPL" in decision.rationale
    assert "SPY shares (conf 0.53)" in decision.rationale


def test_the_share_idea_trades_when_the_option_lane_has_no_contract_to_buy():
    calls: list = []
    decision = _two_way(_mandate(None, calls))

    assert decision is not None
    assert decision.symbol == "SPY"
    assert decision.instrument == "equity"
    assert [c[0] for c in calls] == ["AAPL"]
    # The note names the idea that had no contract, not the one that traded.
    assert "option lane: no qualifying call contract for AAPL" in decision.rationale


def test_the_lane_ranks_its_own_ideas_by_confidence():
    calls: list = []
    selection = _selection(underlying="MSFT", contract="MSFT261218C00200000")
    decision = DecisionAgent().decide(
        _report(),
        [_proposal(symbol="AAPL", confidence=0.47), _proposal(symbol="MSFT", confidence=0.49)],
        PortfolioSnapshot(nav=100_000.0, positions=[]),
        {"AAPL": 200.0, "MSFT": 400.0},
        options=_mandate(selection, calls),
    )

    assert decision is not None
    assert decision.symbol == "MSFT261218C00200000"
    assert [c[0] for c in calls] == ["MSFT"]
    # The lane's best idea was also the best idea outright, so there is no
    # "expressed over" clause to explain.
    assert "option lane" not in decision.rationale


def test_a_pricey_idea_does_not_starve_a_cheap_one():
    """GOOGL's contract is hundreds of dollars, SLV's is $31: the lane looks at
    its runner-up rather than giving up on the first silent chain."""
    calls: list = []

    def resolve(underlying, right, spot, max_cost, target_dte=None):
        calls.append(underlying)
        if underlying != "SLV":
            return None
        return _selection(
            underlying="SLV",
            contract="SLV270104C00040000",
            strike=40.0,
            bid=0.30,
            ask=0.32,
            mid=0.31,
            cost=31.0,
        )

    decision = DecisionAgent().decide(
        _report(),
        [
            _proposal(symbol="GOOGL", confidence=0.47, sector="Technology"),
            _proposal(symbol="SLV", confidence=0.46, sector="Materials"),
        ],
        PortfolioSnapshot(nav=100_000.0, positions=[]),
        {"GOOGL": 300.0, "SLV": 40.0},
        options=OptionMandate(resolve=resolve),
    )

    assert calls == ["GOOGL", "SLV"]
    assert decision is not None
    assert decision.symbol == "SLV270104C00040000"


def test_the_lane_spends_at_most_two_chain_lookups():
    calls: list = []

    def resolve(underlying, right, spot, max_cost, target_dte=None):
        calls.append(underlying)
        return None

    decision = DecisionAgent().decide(
        _report(),
        [
            _proposal(symbol="AAPL", confidence=0.47),
            _proposal(symbol="MSFT", confidence=0.46),
            _proposal(symbol="SLV", confidence=0.45),
        ],
        PortfolioSnapshot(nav=100_000.0, positions=[]),
        {"AAPL": 200.0, "MSFT": 400.0, "SLV": 40.0},
        options=OptionMandate(resolve=resolve),
    )

    assert len(calls) == 2
    # Nothing qualified, so the best idea trades its underlying as before.
    assert decision is not None
    assert decision.symbol == "AAPL"
    assert "no qualifying call contract for AAPL — traded underlying" in decision.rationale


def test_the_lane_waits_for_the_session():
    """A contract cannot fill in a closed session, so the lane does not even look."""
    calls: list = []
    decision = _two_way(_mandate(_selection(), calls), market_open=False)

    assert decision is not None
    assert decision.symbol == "SPY"
    assert calls == []


def test_without_a_mandate_the_share_idea_wins_on_confidence():
    decision = _two_way(None)
    assert decision is not None
    assert decision.symbol == "SPY"
    assert decision.instrument == "equity"
