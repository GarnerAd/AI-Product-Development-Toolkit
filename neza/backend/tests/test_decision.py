"""Unit tests for the DecisionAgent (conflict resolution + veto + sizing)."""
from __future__ import annotations

import pytest

from app.agents.decision import DecisionAgent
from app.schemas.agent import (
    AnalystReport,
    PortfolioSnapshot,
    Position,
    RiskDecision,
    Side,
    StrategyProposal,
)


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


def _proposal(symbol: str, confidence: float = 0.6, side: Side = Side.BUY) -> StrategyProposal:
    return StrategyProposal(
        strategy_id="momentum_n",
        symbol=symbol,
        sector="Consumer",
        side=side,
        entry_rule="",
        exit_rule="",
        params={},
        expected_holding_days=30,
        confidence=confidence,
        backtest_passed=True,
        rationale="",
    )


def test_deduplicates_and_picks_highest() -> None:
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("AAPL", 0.5), _proposal("AAPL", 0.8), _proposal("KO", 0.7)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"AAPL": 100.0, "KO": 100.0},
    )
    assert decision is not None
    assert decision.symbol == "AAPL"  # deduped to its highest confidence


def test_vetoes_when_already_at_cap() -> None:
    """A name already at the single-name cap is vetoed (RiskAgent would reject)."""
    portfolio = PortfolioSnapshot(nav=1_000_000.0, positions=[Position(symbol="KO", sector="Consumer", quantity=2500, price=100.0)])
    decision = DecisionAgent().decide(_report(), [_proposal("KO")], portfolio, {"KO": 100.0})
    assert decision is None  # 25% of NAV already held → capped → vetoed


def test_allows_adding_to_small_position() -> None:
    """A dust holding must not block accumulating a viable candidate."""
    portfolio = PortfolioSnapshot(nav=1_000_000.0, positions=[Position(symbol="KO", sector="Consumer", quantity=50, price=100.0)])
    decision = DecisionAgent().decide(_report(), [_proposal("KO")], portfolio, {"KO": 100.0})
    assert decision is not None  # 0.5% NAV → not capped → allowed (RiskAgent sizes it)


def test_vetoes_sell_without_holding() -> None:
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("KO", side=Side.SELL)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"KO": 100.0},
    )
    assert decision is None


def test_sizing_is_risk_first_and_bounded() -> None:
    """Size is derived from the stop distance, not a flat percentage of NAV.

    A 2 ATR stop on a quiet name is close, so the risk budget alone would allow
    an enormous notional; the per-name ceiling is what keeps one instrument from
    becoming the portfolio. Both bounds are asserted here because either one
    silently drifting is how a "small" position becomes a concentrated bet.
    """
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("KO", 0.5)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"KO": 100.0},
    )
    assert decision is not None
    assert decision.stop_loss < decision.price
    assert decision.target > decision.price
    assert "momentum_n" in decision.rationale

    # The stop distance is the R, and the trade must not risk more than the
    # per-trade budget (0.75% of NAV, tilted down for lower confidence).
    risk = decision.quantity * (decision.price - decision.stop_loss)
    assert risk <= 1_000_000.0 * 0.0075 + 1e-6
    # Prices are rounded to the venue's tick, so compare to 4dp not exactly.
    assert decision.risk_per_unit == pytest.approx(decision.price - decision.stop_loss, abs=1e-3)
    assert decision.atr == pytest.approx(decision.risk_per_unit / 2.0, abs=1e-3)
    # 2.5R target.
    assert decision.target - decision.price == pytest.approx(2.5 * decision.risk_per_unit, abs=1e-3)
    # And never more than 12% of NAV in one name.
    assert decision.quantity * decision.price <= 1_000_000.0 * 0.12 + 1e-6


def test_volatile_symbol_gets_a_wider_stop_than_a_quiet_one() -> None:
    """The stop scales with the instrument; it is not a fixed 5%."""
    quiet = DecisionAgent().decide(
        _report(), [_proposal("KO", 0.6)], PortfolioSnapshot(nav=1_000_000.0), {"KO": 100.0}
    )
    wild = DecisionAgent().decide(
        _report(), [_proposal("ETH/USD", 0.6)], PortfolioSnapshot(nav=1_000_000.0), {"ETH/USD": 100.0}
    )
    assert quiet is not None and wild is not None
    quiet_stop_pct = (quiet.price - quiet.stop_loss) / quiet.price
    wild_stop_pct = (wild.price - wild.stop_loss) / wild.price
    assert wild_stop_pct > quiet_stop_pct


def test_bad_news_vetoes_the_buy() -> None:
    report = _report()
    report.news_scores = {"KO": -0.6}
    decision = DecisionAgent().decide(
        report, [_proposal("KO")], PortfolioSnapshot(nav=1_000_000.0), {"KO": 100.0}
    )
    assert decision is None


def test_news_event_risk_vetoes_even_with_a_neutral_score() -> None:
    report = _report()
    report.news_scores = {"KO": 0.0}
    report.news_flags = {"KO": "earnings"}
    decision = DecisionAgent().decide(
        report, [_proposal("KO")], PortfolioSnapshot(nav=1_000_000.0), {"KO": 100.0}
    )
    assert decision is None


def test_good_news_does_not_override_the_bad_news_veto_on_another_name() -> None:
    """Scoring is per symbol: one name's good news must not rescue another's."""
    report = _report()
    report.news_scores = {"KO": -0.6, "AAPL": 0.8}
    decision = DecisionAgent().decide(
        report,
        [_proposal("KO", 0.9), _proposal("AAPL", 0.5)],
        PortfolioSnapshot(nav=1_000_000.0),
        {"KO": 100.0, "AAPL": 100.0},
    )
    assert decision is not None
    assert decision.symbol == "AAPL"


def test_excluded_symbol_is_skipped_and_next_candidate_chosen() -> None:
    """The orchestrator's challenge loop: Risk refused AAPL, ask for the next."""
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("AAPL", 0.9), _proposal("KO", 0.5)],
        PortfolioSnapshot(nav=1_000_000.0),
        {"AAPL": 100.0, "KO": 100.0},
        exclude={"AAPL"},
    )
    assert decision is not None
    assert decision.symbol == "KO"


def test_revise_accepts_a_risk_counter_offer() -> None:
    decision = DecisionAgent().decide(
        _report(), [_proposal("KO", 0.5)], PortfolioSnapshot(nav=1_000_000.0), {"KO": 100.0}
    )
    assert decision is not None
    counter = RiskDecision(
        approved=False,
        reasons=["sector exposure would exceed 40%"],
        symbol=decision.symbol,
        side=decision.side,
        quantity=0,
        details={"negotiable": True, "max_quantity": 10},
    )
    revised = DecisionAgent().revise(decision, counter)
    assert revised is not None
    assert revised.quantity == 10
    assert "counter-offer" in revised.rationale


def test_revise_declines_when_the_gate_did_not_offer_anything() -> None:
    decision = DecisionAgent().decide(
        _report(), [_proposal("KO", 0.5)], PortfolioSnapshot(nav=1_000_000.0), {"KO": 100.0}
    )
    assert decision is not None
    hard = RiskDecision(
        approved=False,
        reasons=["outside market hours"],
        symbol=decision.symbol,
        side=decision.side,
        quantity=0,
    )
    assert DecisionAgent().revise(decision, hard) is None


def test_prefers_crypto_when_market_closed() -> None:
    """Overnight: an equity pick can never fill, so prefer the tradable crypto."""
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("JNJ", 0.9), _proposal("ETH/USD", 0.5)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"JNJ": 100.0, "ETH/USD": 3000.0},
        market_open=False,
    )
    assert decision is not None
    assert "/" in decision.symbol  # crypto picked over the higher-confidence equity


def test_equity_picked_when_market_open() -> None:
    """During hours, still pick the highest-confidence candidate (equity)."""
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("JNJ", 0.9), _proposal("ETH/USD", 0.5)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"JNJ": 100.0, "ETH/USD": 3000.0},
        market_open=True,
    )
    assert decision is not None
    assert "/" not in decision.symbol  # equity wins on confidence during hours


def test_a_rule_with_no_stake_left_is_not_in_the_cycle() -> None:
    """A factor of zero is not a small bet: the rule is not asked at all."""
    decision = DecisionAgent().decide(
        _report(),
        [_proposal("AAPL", 0.8)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"AAPL": 100.0},
        sizing={"momentum_n": {"factor": 0.0, "note": "bankroll 0.0R of 8"}},
    )
    assert decision is None


def test_a_rich_rule_outranks_a_poor_one_on_the_same_confidence() -> None:
    """The bankroll is a vote on which idea gets the capital, not just its size."""
    rich = _proposal("AAPL", 0.6).model_copy(update={"strategy_id": "breakout"})
    poor = _proposal("KO", 0.6)
    decision = DecisionAgent().decide(
        _report(),
        [poor, rich],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"AAPL": 100.0, "KO": 100.0},
        sizing={
            "breakout": {"factor": 2.0, "note": "tape agrees · bankroll 16.0R of 8"},
            "momentum_n": {"factor": 0.5, "note": "bankroll 4.0R of 8"},
        },
    )
    assert decision is not None
    assert decision.symbol == "AAPL"


def test_the_sizing_factor_scales_the_trade_and_says_so() -> None:
    par = DecisionAgent().decide(
        _report(),
        [_proposal("AAPL", 0.6)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"AAPL": 100.0},
    )
    rich = DecisionAgent().decide(
        _report(),
        [_proposal("AAPL", 0.6)],
        PortfolioSnapshot(nav=1_000_000.0, positions=[]),
        {"AAPL": 100.0},
        sizing={"momentum_n": {"factor": 2.0, "note": "tape agrees · bankroll 16.0R of 8"}},
    )
    assert par is not None and rich is not None
    assert rich.quantity == pytest.approx(par.quantity * 2.0, rel=1e-3)
    assert "sized 2.00×" in rich.rationale
    assert "sized" not in par.rationale  # the ordinary size needs no explanation