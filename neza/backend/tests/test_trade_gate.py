"""Unit tests for the manual-order gate (pure function, no network)."""
from __future__ import annotations

from app.services import trade_gate


def _gate(**overrides) -> trade_gate.GateReport:
    params: dict = {
        "symbol": "NVDA",
        "side": "buy",
        "quantity": 0.1,
        "order_type": "market",
        "limit_price": None,
        "stop_loss": 95.0,
        "last_price": 100.0,
        "equity": 1000.0,
        "buying_power": 1000.0,
        "held_quantity": 0.0,
        "held_market_value": 0.0,
        "crypto_status": "ACTIVE",
        "market_open": True,
        "kill_switch": False,
        "mode": "paper",
    }
    params.update(overrides)
    return trade_gate.evaluate(**params)


def test_clean_order_has_no_findings() -> None:
    report = _gate()

    assert report.blockers == []
    assert report.warnings == []
    assert report.order_value == 10.0


def test_kill_switch_blocks() -> None:
    report = _gate(kill_switch=True)

    assert any("kill switch" in b for b in report.blockers)


def test_selling_more_than_held_blocks() -> None:
    report = _gate(side="sell", quantity=5.0, held_quantity=0.0)

    assert any("cannot sell" in b for b in report.blockers)


def test_insufficient_buying_power_blocks() -> None:
    report = _gate(buying_power=5.0)

    assert any("buying power" in b for b in report.blockers)


def test_position_cap_warns_in_paper_but_blocks_in_live() -> None:
    """The 25% cap is advice with paper money and law with real money."""
    paper = _gate(quantity=3.0)  # 300 of 1000 equity
    live = _gate(quantity=3.0, mode="live")

    assert paper.blockers == []
    assert any("25% cap" in w for w in paper.warnings)
    assert any("25% cap" in b for b in live.blockers)


def test_missing_stop_loss_warns_for_equity_buy() -> None:
    report = _gate(stop_loss=None)

    assert any("stop-loss" in w for w in report.warnings)


def test_stop_above_entry_blocks_a_buy() -> None:
    report = _gate(stop_loss=105.0)

    assert any("must be below the entry" in b for b in report.blockers)


def test_penny_screen_exempts_crypto() -> None:
    """XRP at 0.78 is not a penny stock, so the $5 floor must not apply."""
    report = _gate(symbol="XRP/USD", last_price=0.7816, quantity=10.0, stop_loss=None)

    assert report.blockers == []
    assert not any("minimum" in w for w in report.warnings)


def test_crypto_disabled_blocks() -> None:
    report = _gate(symbol="BTC/USD", crypto_status="NOT_ACTIVE", stop_loss=None)

    assert any("crypto trading is not enabled" in b for b in report.blockers)


def test_closed_market_warns_for_equities_only() -> None:
    equity = _gate(market_open=False)
    crypto = _gate(symbol="BTC/USD", market_open=False, stop_loss=None)

    assert any("market is closed" in w for w in equity.warnings)
    assert not any("market is closed" in w for w in crypto.warnings)


def test_limit_order_is_valued_at_the_limit_not_the_last_print() -> None:
    report = _gate(
        order_type="limit",
        limit_price=200.0,
        quantity=1.0,
        stop_loss=190.0,
        last_price=100.0,
    )

    assert report.order_value == 200.0
    assert report.reference_price == 200.0
