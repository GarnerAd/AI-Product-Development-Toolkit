"""Unit tests for the portfolio analytics (offline, deterministic)."""
from __future__ import annotations

from app.services.portfolio import attribution, blackscholes, service, stress, var
from app.services.portfolio.returns import generate_returns


def test_overview_payload_shape() -> None:
    overview = service.overview()
    assert overview["summary"]["nav"] == 1_000_000.0
    assert len(overview["sleeves"]) == 4
    assert len(overview["attribution"]) == 9
    assert len(overview["var"]["methods"]) == 6  # 3 methods × 2 confidences
    assert len(overview["stress"]) == 4
    assert overview["summary"]["risk_zone"] in {"green", "amber", "red"}


def test_brinson_fachler_decomposes() -> None:
    returns = generate_returns()
    items = attribution.brinson_fachler(returns)
    for item in items:
        total = item["allocation_bps"] + item["selection_bps"] + item["interaction_bps"]
        assert abs(item["total_bps"] - total) < 0.03


def test_var_positive_and_kupiec_bounded() -> None:
    returns = generate_returns()
    methods = var.var_methods(returns)
    assert all(m["value_usd"] > 0 for m in methods)
    pr = var.portfolio_returns(returns)
    kupiec = var.kupiec(pr)
    assert 0.0 <= kupiec["p_value"] <= 1.0
    assert kupiec["observations"] > 0


def test_black_scholes_greeks_signs() -> None:
    call = blackscholes.greeks("call", 600.0, 600.0, 0.25, 0.04, 0.2)
    assert 0.4 < call["delta"] < 0.7
    assert call["gamma"] > 0
    assert call["vega"] > 0
    assert call["theta"] < 0  # long option loses time value

    put = blackscholes.greeks("put", 600.0, 600.0, 0.25, 0.04, 0.2)
    assert -0.7 < put["delta"] < -0.4
    assert put["gamma"] > 0
    assert put["vega"] > 0


def test_stress_has_losing_scenario() -> None:
    scenarios = stress.evaluate()
    assert any(s["pnl"] < 0 for s in scenarios)
    assert all(s["pnl_pct"] > -1.0 for s in scenarios)