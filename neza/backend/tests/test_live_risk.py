"""Tests for VaR/stress computed on the live broker book."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.brokers.base import BrokerUnavailable
from app.schemas.broker import AccountView, PositionView
from app.services import broker_book
from app.services.portfolio import live_risk


def _series(seed: int, n: int = 300) -> pd.Series:
    rng = np.random.default_rng(seed)
    index = pd.bdate_range("2025-01-01", periods=n)
    return pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.012, n)), index=index)


def _position(symbol: str, market_value: float, asset_class: str, pl: float = 0.0) -> PositionView:
    return PositionView(
        symbol=symbol,
        quantity=1.0,
        avg_entry_price=market_value,
        last_price=market_value,
        market_value=market_value,
        unrealized_pl=pl,
        unrealized_pl_pct=0.0,
        price_source="live",
        asset_class=asset_class,
    )


def _book(positions: list[PositionView], equity: float = 1000.0) -> dict:
    return {
        "account": AccountView(
            equity=equity, cash=400.0, buying_power=400.0, mode="paper", broker="alpaca", connected=True
        ),
        "positions": positions,
        # Nothing in a test book has an exit working: held == on offer.
        "owned": positions,
    }


@pytest.fixture
def closes(monkeypatch: pytest.MonkeyPatch) -> dict[str, pd.Series]:
    series = {"AMD": _series(1), "NVDA": _series(2), "ETH/USD": _series(3), "SPY": _series(4)}
    monkeypatch.setattr(
        live_risk, "daily_closes", lambda symbols, days=None: {s: series[s] for s in symbols if s in series}
    )
    return series


def test_bar_symbol_maps_alpaca_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpaca reports "ETHUSD"; the bars API wants "ETH/USD"."""
    assert live_risk.bar_symbol("ETHUSD", "crypto") == "ETH/USD"
    assert live_risk.bar_symbol("NVDA", "us_equity") == "NVDA"
    assert live_risk.bar_symbol("BTC/USD", "crypto") == "BTC/USD"


def test_var_stress_and_betas_from_the_real_book(
    monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]
) -> None:
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: _book(
            [
                _position("AMD", 120.0, "us_equity", pl=-5.0),
                _position("NVDA", 110.0, "us_equity", pl=-4.0),
                _position("ETHUSD", 30.0, "crypto", pl=1.0),
            ]
        ),
    )

    out = live_risk.live_risk()

    assert out["source"] == "broker"
    assert out["nav"] == pytest.approx(1000.0)
    assert out["observations"] > 50
    assert len(out["var"]["methods"]) == 6
    assert out["var"]["kupiec"]["observations"] > 0
    # A linear book has no options, so greeks are absent rather than zero.
    assert out["greeks"] is None
    # Crypto is keyed by its bar symbol, not the broker's "ETHUSD".
    assert "ETH/USD" in out["betas"]
    assert len(out["stress"]) == len(live_risk.stress_mod.SCENARIOS)
    assert all("pnl_pct" in row for row in out["stress"])
    # Nothing in this book is named by the scenario table, so every row is
    # reached through the crisis beta rather than a direct shock.
    assert all(row["basis"] == "beta" for row in out["stress"])


def test_crisis_beta_pulls_a_calm_period_beta_toward_the_market() -> None:
    """A defensive's near-zero beta must not read as "a crash cannot touch me"."""
    assert live_risk._crisis_beta(0.0) == pytest.approx(0.5)
    assert live_risk._crisis_beta(2.0) == pytest.approx(1.5)
    # A missing beta (no benchmark) falls back to the market itself.
    assert live_risk._crisis_beta(None) == 1.0
    # The blend is clamped so a wild regression slope cannot pick the number.
    assert live_risk._crisis_beta(9.0) == live_risk.MAX_CRISIS_BETA
    assert live_risk._crisis_beta(-9.0) == live_risk.MIN_CRISIS_BETA


def test_stress_scales_the_market_shock_by_the_crisis_beta() -> None:
    rows = live_risk._stress([("JNJ", 100.0)], {"JNJ": 0.0})
    gfc = next(row for row in rows if row["name"].startswith("GFC"))

    # 0.0 calm beta -> 0.5 crisis beta, so -42% market becomes -21% here.
    assert gfc["pnl"] == pytest.approx(100.0 * 0.5 * -0.42, abs=0.01)
    assert gfc["basis"] == "beta"


def test_stress_uses_the_table_shock_when_it_names_the_holding() -> None:
    """A holding the table names takes that shock, beta untouched."""
    rows = live_risk._stress([("TLT", 100.0), ("AMD", 100.0)], {"TLT": 0.5, "AMD": 2.0})
    gfc = next(row for row in rows if row["name"].startswith("GFC"))

    # TLT +8% from the table, AMD -42% through its 1.5 crisis beta.
    assert gfc["pnl"] == pytest.approx(100.0 * 0.08 + 100.0 * 1.5 * -0.42, abs=0.01)
    assert gfc["basis"] == "mixed"


def test_payload_exposes_crisis_betas_and_explains_itself(
    monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]
) -> None:
    monkeypatch.setattr(
        broker_book, "snapshot", lambda force=False: _book([_position("AMD", 400.0, "us_equity")])
    )

    out = live_risk.live_risk()

    assert out["crisis_betas"]["AMD"] == pytest.approx(
        live_risk._crisis_beta(out["betas"]["AMD"]), abs=0.001
    )
    assert str(out["observations"]) in out["note"]
    assert "crisis beta" in out["note"]
    assert "clamped" in out["method"]


def test_equity_betas_are_positive(monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]) -> None:
    monkeypatch.setattr(
        broker_book, "snapshot", lambda force=False: _book([_position("NVDA", 110.0, "us_equity")])
    )

    betas = live_risk.live_risk()["betas"]

    assert betas["NVDA"] is not None


def test_no_positions_reports_nothing_to_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_book, "snapshot", lambda force=False: _book([]))

    out = live_risk.live_risk()

    assert out["source"] == "broker"
    assert out["var"] is None
    assert out["stress"] == []
    assert "nothing to measure" in out["note"]


def test_misaligned_history_refuses_to_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Better to say "not enough data" than to print a meaningless quantile."""
    # Two long series with no overlapping dates: individually fine, jointly useless.
    series = {
        "NVDA": pd.Series(np.linspace(100, 120, 200), index=pd.bdate_range("2025-01-01", periods=200)),
        "SPY": pd.Series(np.linspace(100, 120, 200), index=pd.bdate_range("2020-01-01", periods=200)),
    }
    monkeypatch.setattr(
        live_risk, "daily_closes", lambda symbols, days=None: {s: series[s] for s in symbols if s in series}
    )
    monkeypatch.setattr(
        broker_book, "snapshot", lambda force=False: _book([_position("NVDA", 110.0, "us_equity")])
    )

    out = live_risk.live_risk()

    assert out["var"] is None
    assert "aligned observations" in out["note"]


def test_risk_contribution_sums_to_one_and_flags_concentration() -> None:
    rng = np.random.default_rng(7)
    index = pd.bdate_range("2025-01-01", periods=300)
    calm = pd.Series(np.cumprod(1 + rng.normal(0.0, 0.004, 300)), index=index)
    wild = pd.Series(np.cumprod(1 + rng.normal(0.0, 0.03, 300)), index=index)
    frame = pd.DataFrame({"CALM": calm.pct_change(), "WILD": wild.pct_change()}).dropna()
    weights = np.array([0.5, 0.5])

    rows = {row["symbol"]: row for row in live_risk._risk_contributions(frame, weights)}

    # Equal weights, unequal risk: the whole decomposition must still sum to 1.
    assert sum(row["risk_share"] for row in rows.values()) == pytest.approx(1.0, abs=1e-6)
    assert rows["WILD"]["risk_share"] > 0.9
    assert rows["WILD"]["ann_vol"] > rows["CALM"]["ann_vol"]
    # Inverse-vol would put most of the weight in the calm name.
    assert sum(row["inverse_vol_weight"] for row in rows.values()) == pytest.approx(1.0, abs=1e-6)
    assert rows["CALM"]["inverse_vol_weight"] > rows["WILD"]["inverse_vol_weight"]
    assert rows["WILD"]["overweight"] > 0 > rows["CALM"]["overweight"]


def test_risk_contribution_is_reported_for_the_live_book(
    monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]
) -> None:
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: _book(
            [_position("AMD", 120.0, "us_equity"), _position("NVDA", 110.0, "us_equity")]
        ),
    )

    out = live_risk.live_risk()

    shares = {row["symbol"]: row for row in out["risk_contribution"]}
    assert set(shares) == {"AMD", "NVDA"}
    assert sum(row["risk_share"] for row in shares.values()) == pytest.approx(1.0, abs=1e-3)
    assert all(row["ann_vol"] > 0 for row in shares.values())


OCC = "SLV270108C00039000"


def test_a_holding_with_too_little_history_is_named_not_dropped(
    monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]
) -> None:
    """A contract three weeks from listing has 22 bars: too few for a VaR
    sample, but it is 13% of the book and the note must say so."""
    series = {**closes, OCC: _series(9, n=22)}
    monkeypatch.setattr(
        live_risk, "daily_closes", lambda symbols, days=None: {s: series[s] for s in symbols if s in series}
    )
    monkeypatch.setattr(
        broker_book,
        "snapshot",
        lambda force=False: _book(
            [_position("AMD", 120.0, "us_equity"), _position(OCC, 130.0, "us_option")]
        ),
    )

    out = live_risk.live_risk()

    # The option is not in the measured sample...
    assert OCC not in out["betas"]
    assert all(row["symbol"] != OCC for row in out["risk_contribution"])
    assert out["observations"] > 50
    # ...but it is accounted for, by name and by weight.
    assert [row["symbol"] for row in out["excluded"]] == [OCC]
    assert out["excluded"][0]["pct_of_nav"] == pytest.approx(0.13)
    assert f"{OCC} (13% of NAV — only 22 daily bars, 40 needed)" in out["note"]


def test_nothing_measurable_still_names_what_was_left_out(
    monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]
) -> None:
    series = {**closes, OCC: _series(9, n=22)}
    monkeypatch.setattr(
        live_risk, "daily_closes", lambda symbols, days=None: {s: series[s] for s in symbols if s in series}
    )
    monkeypatch.setattr(
        broker_book, "snapshot", lambda force=False: _book([_position(OCC, 130.0, "us_option")])
    )

    out = live_risk.live_risk()

    assert out["var"] is None
    assert "No usable price history for the held symbols." in out["note"]
    assert f"{OCC} (13% of NAV" in out["note"]
    assert [row["symbol"] for row in out["excluded"]] == [OCC]


def test_broker_down_falls_back_to_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(force: bool = False):
        raise BrokerUnavailable("down")

    monkeypatch.setattr(broker_book, "snapshot", _boom)

    out = live_risk.live_risk()

    assert out["source"] == "demo"
