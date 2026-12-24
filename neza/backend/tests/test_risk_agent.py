"""Unit tests for the deterministic RiskAgent (required by the spec).

Each rule is exercised independently so a regression in any check is caught.
"""
from __future__ import annotations

import pytest

from app.agents.risk import RiskAgent
from app.schemas.agent import Position, RiskContext, RiskLimits, Side, TradeDecision

risk = RiskAgent()


def ctx(**overrides) -> RiskContext:
    base = dict(
        nav=1_000_000.0,
        positions=[],
        daily_pnl=0.0,
        drawdown=0.0,
        trades_today=0,
        market_open=True,
        avg_volume=10_000_000,
        last_price=100.0,
    )
    base.update(overrides)
    return RiskContext(**base)


def decision(**overrides) -> TradeDecision:
    base = dict(
        symbol="AAPL",
        sector="Technology",
        side=Side.BUY,
        quantity=100,
        price=100.0,
        stop_loss=95.0,
        target=110.0,
        confidence=0.7,
        rationale="test",
    )
    base.update(overrides)
    return TradeDecision(**base)


def test_approves_valid_buy() -> None:
    assert risk.check(decision(), ctx()).approved


def test_buy_negotiates_down_to_available_cash() -> None:
    """A buy bigger than the cash is counter-offered at the affordable size."""
    out = risk.check(decision(quantity=1000, price=100.0), ctx(cash=25_000.0))

    assert not out.approved
    assert out.details["negotiable"] is True
    assert out.details["max_quantity"] == 249  # floor(25_000 * .999 / 100)
    assert "insufficient buying power" in out.reasons[0]


def test_buy_is_denied_when_nothing_fits_the_cash() -> None:
    out = risk.check(decision(quantity=10, price=100.0), ctx(cash=25.0))

    assert not out.approved
    assert out.details.get("negotiable") is False
    assert "insufficient buying power" in out.reasons[0]


def test_sells_are_not_screened_on_cash() -> None:
    held = Position(symbol="AAPL", sector="Technology", quantity=10, price=100.0)
    out = risk.check(
        decision(side=Side.SELL, quantity=10, price=100.0, stop_loss=105.0),
        ctx(cash=0.0, positions=[held]),
    )
    assert out.approved


def test_cash_unknown_skips_the_buying_power_screen() -> None:
    assert risk.check(decision(quantity=1000, price=100.0), ctx()).approved


def test_crypto_buys_size_against_the_learned_crypto_cash() -> None:
    """A crypto add is capped by the wallet pool Alpaca reported as available."""
    out = risk.check(
        decision(symbol="XRP/USD", sector="Crypto", quantity=60.0, price=0.79, stop_loss=0.74),
        ctx(cash=200.0, crypto_cash=35.0),
    )

    assert not out.approved
    assert out.details["negotiable"] is True
    # 3% broker fee buffer on crypto (`0.97`), not the equity sliver.
    assert out.details["max_quantity"] == pytest.approx(35.0 * 0.97 / 0.79, rel=1e-3)
    assert "insufficient buying power ($35.00 available)" in out.reasons[0]


def test_crypto_cash_does_not_cap_equity_buys() -> None:
    out = risk.check(decision(quantity=100, price=100.0), ctx(cash=200_000.0, crypto_cash=35.0))
    assert out.approved


def test_crypto_trades_outside_equity_hours() -> None:
    """Crypto has no session: a Saturday crypto buy must not be vetoed."""
    result = risk.check(
        decision(symbol="BTC/USD", sector="Crypto", price=47691.5, stop_loss=45000.0),
        ctx(market_open=False, last_price=47691.5),
    )

    assert result.approved, result.reasons


def test_equity_is_still_blocked_outside_hours() -> None:
    result = risk.check(decision(), ctx(market_open=False))

    assert not result.approved
    assert "outside market hours" in result.reasons


def test_crypto_is_exempt_from_the_penny_and_volume_screens() -> None:
    """XRP at 0.78 with coin-denominated volume is not a penny stock."""
    result = risk.check(
        decision(symbol="XRP/USD", sector="Crypto", price=0.78, stop_loss=0.74),
        ctx(market_open=False, last_price=0.78, avg_volume=1_000),
    )

    assert result.approved, result.reasons


def test_low_priced_equity_is_still_rejected() -> None:
    result = risk.check(decision(price=0.78, stop_loss=0.74), ctx(last_price=0.78))

    assert not result.approved
    assert "below minimum" in result.reasons[0]


def test_rejects_missing_stop_loss() -> None:
    result = risk.check(decision(stop_loss=None), ctx())
    assert not result.approved
    assert "stop-loss" in result.reasons[0]


def test_rejects_stop_above_entry_for_buy() -> None:
    assert not risk.check(decision(stop_loss=105.0), ctx()).approved


def test_rejects_stop_below_entry_for_short() -> None:
    result = risk.check(decision(side=Side.SELL, stop_loss=95.0, price=100.0), ctx())
    assert not result.approved


def test_rejects_penny_stock() -> None:
    assert not risk.check(decision(), ctx(last_price=3.0)).approved


def test_rejects_low_volume() -> None:
    assert not risk.check(decision(), ctx(avg_volume=10_000)).approved


def test_a_thin_share_count_clears_on_dollar_volume() -> None:
    """FXE trades ~68k shares a day at ~$99: $6.7M, not a liquidity problem.

    The 500k share bar is calibrated on a $5 stock, so it would refuse every
    high-priced ETF the FX sleeve proxies.
    """
    result = risk.check(
        decision(symbol="FXE", sector="FX", price=99.0, stop_loss=96.0),
        ctx(avg_volume=68_000, last_price=99.0),
    )

    assert result.approved, result.reasons


def test_low_dollar_volume_is_still_rejected() -> None:
    # 10k shares at $100 is $1M a day: below the $2.5M notional floor.
    result = risk.check(decision(), ctx(avg_volume=10_000, last_price=100.0))

    assert not result.approved
    assert "below minimum" in result.reasons[0]


def test_rejects_outside_hours() -> None:
    assert not risk.check(decision(), ctx(market_open=False)).approved


def test_daily_loss_halts_trading() -> None:
    result = risk.check(decision(), ctx(daily_pnl=-40_000.0))
    assert not result.approved
    assert result.halt_trading
    assert result.halt_reason == "daily_loss"


def test_drawdown_halts_trading() -> None:
    result = risk.check(decision(), ctx(drawdown=-0.20))
    assert not result.approved
    assert result.halt_trading
    assert result.halt_reason == "max_drawdown"


def test_rejects_max_trades_per_day() -> None:
    assert not risk.check(decision(), ctx(trades_today=20)).approved


def test_reduces_size_when_position_over_limit() -> None:
    positions = [Position(symbol="AAPL", sector="Technology", quantity=1800, price=100.0)]
    result = risk.check(decision(quantity=1000, price=100.0), ctx(positions=positions))
    assert result.approved
    assert result.quantity == 700  # capped so 180k -> 250k (25% single-name cap)
    assert result.details.get("quantity_reduced") is True


def test_crypto_size_reduction_never_rounds_over_the_cap() -> None:
    """The reduced size must be floored, not rounded: rounding up breaches the cap.

    Live case: NAV $888.33, 0.102195 ETH @ $1459.06 leaves $73.09 of room, so
    max_q is 0.050014299...; round(..., 8) gives 0.0500143, which puts the
    position $0.0000013 over the 25% cap. The old code then failed its own
    "position limit check" and denied an order that fitted.
    """
    positions = [Position(symbol="ETH/USD", sector="Crypto", quantity=0.102195, price=1459.06)]
    result = risk.check(
        decision(
            symbol="ETH/USD", sector="Crypto", quantity=0.08, price=1459.06,
            stop_loss=1345.0, target=1742.86,
        ),
        ctx(nav=888.33, positions=positions, last_price=1459.06),
    )

    assert result.approved, result.reasons
    assert result.quantity == 0.05001429
    assert 0.102195 * 1459.06 + result.quantity * 1459.06 <= 888.33 * 0.25 + 1e-9


def test_cap_room_below_minimum_order_is_denied_not_approved() -> None:
    """$1.10 of headroom is not a trade Alpaca accepts, so risk must say no.

    Live case (16:30 cycle): the ETH add was "approved" at 0.00088766 ETH
    (~$1.30); the broker answered 403 "cost basis must be >= minimal amount of
    order 10" and the cycle died. Denying here lets the decision agent fall
    back to its next candidate instead.
    """
    positions = [Position(symbol="ETH/USD", sector="Crypto", quantity=0.151457, price=1459.06)]
    result = risk.check(
        decision(symbol="ETH/USD", sector="Crypto", quantity=0.0294988, price=1459.06, stop_loss=1345.0),
        ctx(nav=888.33, positions=positions, last_price=1459.06),
    )

    assert not result.approved
    assert "below the $10 minimum order" in result.reasons[0]
    assert "leaves $" in result.reasons[0]


def test_order_below_minimum_notional_is_denied() -> None:
    """A request that is simply too small is refused before the broker sees it."""
    result = risk.check(
        decision(symbol="ETH/USD", sector="Crypto", quantity=0.005, price=1459.06, stop_loss=1345.0),
        ctx(nav=888.33, last_price=1459.06),
    )

    assert not result.approved
    assert "below the $10 minimum order" in result.reasons[0]


def test_rejects_position_already_at_limit() -> None:
    positions = [Position(symbol="AAPL", sector="Technology", quantity=2500, price=100.0)]
    assert not risk.check(decision(quantity=100, price=100.0), ctx(positions=positions)).approved


def test_rejects_sector_exposure() -> None:
    positions = [Position(symbol="MSFT", sector="Technology", quantity=1000, price=350.0)]
    assert not risk.check(decision(quantity=1000, price=100.0), ctx(positions=positions)).approved


def test_rejects_total_exposure() -> None:
    positions = [Position(symbol="MSFT", sector="Technology", quantity=1000, price=1300.0)]
    assert not risk.check(decision(quantity=10, price=100.0), ctx(positions=positions)).approved


def test_custom_limits_are_respected() -> None:
    strict = RiskAgent(limits=RiskLimits(max_position_pct=0.05))
    positions = [Position(symbol="AAPL", sector="Technology", quantity=500, price=100.0)]  # 50k = 5% limit
    assert not strict.check(decision(quantity=10, price=100.0), ctx(positions=positions)).approved