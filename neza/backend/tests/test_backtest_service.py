"""Tests for the backtest service's real-vs-synthetic data selection."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import service


@pytest.fixture(autouse=True)
def _clear_cache():
    service._DATA_CACHE.clear()
    yield
    service._DATA_CACHE.clear()


def _frame(n: int = 400, start: float = 100.0) -> pd.DataFrame:
    index = pd.bdate_range("2024-01-01", periods=n)
    close = np.linspace(start, start * 1.5, n)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 1e6),
        },
        index=index,
    )


def test_uses_real_bars_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _frame()
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(service, "frame_for", lambda symbol: frame)

    ohlcv, _benchmark, source = service._data("AAPL", 252)

    assert source == "real"
    assert len(ohlcv) == 252
    assert float(ohlcv["close"].iloc[-1]) == pytest.approx(float(frame["close"].iloc[-1]))


def test_falls_back_to_synthetic_without_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(service, "frame_for", lambda symbol: None)

    ohlcv, _benchmark, source = service._data("AAPL", 252)

    assert source == "synthetic"
    assert len(ohlcv) == 252


def test_disabled_flag_never_asks_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(service, "real_bars_enabled", lambda: False)
    monkeypatch.setattr(service, "frame_for", lambda symbol: asked.append(symbol) or _frame())

    _ohlcv, _benchmark, source = service._data("AAPL", 252)

    assert source == "synthetic"
    assert asked == []


def test_crypto_is_benchmarked_against_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Comparing a 24/7 pair against SPY would measure the weekend gap."""
    asked: list[str] = []
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(
        service, "frame_for", lambda symbol: (asked.append(symbol), _frame())[1]
    )

    service._data("ETH/USD", 252)

    assert asked[0] == "ETH/USD"
    assert "BTC/USD" in asked


def test_equities_are_benchmarked_against_spy(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(
        service, "frame_for", lambda symbol: (asked.append(symbol), _frame())[1]
    )

    service._data("NVDA", 252)

    assert "SPY" in asked


def test_backtest_response_reports_its_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(service, "frame_for", lambda symbol: _frame())

    out = service.run_backtest("momentum_n", {}, "AAPL", 252)

    assert out["source"] == "real"
    assert out["symbol"] == "AAPL"
    assert len(out["series"]["dates"]) == 252
    assert len(out["series"]["equity"]) == 252


def test_optimization_response_reports_its_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "real_bars_enabled", lambda: True)
    monkeypatch.setattr(service, "frame_for", lambda symbol: _frame())

    out = service.run_optimization("momentum_n", "AAPL", 252)

    assert out["source"] == "real"
    assert out["n_trials"] >= 1


def test_warmup_is_reported_so_a_one_trade_run_is_explicable() -> None:
    """A 252-bar lookback leaves half of a 504-bar window unable to hold.

    Without reporting it, "1 trade" reads like a selective strategy instead of
    a window that only allowed one decision. `first_signal_bar` is the first bar
    the strategy could act on, which is >= the lookback and data-dependent.
    """
    result = service.run_backtest("momentum_12_1", {}, "SPY", 504)

    config = result["config"]
    assert config["first_signal_bar"] >= 252  # cannot act before the lookback
    assert config["tradable_bars"] == 504 - config["first_signal_bar"]
    assert result["metrics"]["n_trials"] == 3  # the strategy's parameter grid


def test_risk_free_rate_lowers_sharpe_and_alpha(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sharpe/alpha default to rf=0; enabling a rate must move them down.

    The default stays 0.0 on purpose: the gate's thresholds were calibrated on
    the raw ratio, so changing this silently would change what trades.
    """
    from app.services.backtest.metrics import alpha_beta, sharpe_of

    rng = np.random.default_rng(7)
    returns = rng.normal(0.0005, 0.01, 500)
    benchmark = rng.normal(0.0004, 0.011, 500)

    assert sharpe_of(returns, 0.0) > sharpe_of(returns, 0.04)
    alpha_zero, beta_zero = alpha_beta(returns, benchmark, 0.0)
    alpha_rf, beta_rf = alpha_beta(returns, benchmark, 0.04)
    assert alpha_rf < alpha_zero
    assert beta_rf == pytest.approx(beta_zero)  # beta is unaffected by rf

    default = service.run_backtest("momentum_12_1", {}, "SPY", 504)["metrics"]
    assert default["risk_free"] == 0.0


def test_single_trial_optimization_reports_a_probability() -> None:
    """buy_hold has an empty grid, so n_trials == 1.

    The old code returned `best_sharpe` itself in that branch, so /optimize
    reported 0.522 while /run reported 1.0 for the same field — one of them a
    ratio, the other a probability. `expected_max_sharpe(1)` is 0, so the
    deflated Sharpe degenerates cleanly to PSR(SR > 0).
    """
    out = service.run_optimization("buy_hold", "SPY", 504)

    assert out["n_trials"] == 1
    assert 0.0 <= out["deflated_sharpe"] <= 1.0
    if out["best_sharpe"] > 0.1:
        assert out["deflated_sharpe"] != pytest.approx(out["best_sharpe"])


def test_request_rejects_a_window_with_no_room_for_a_strategy() -> None:
    """A 10-bar run used to return 200 with an all-cash curve and real-looking CAGR."""
    from pydantic import ValidationError

    from app.schemas.backtest import BacktestRequest

    with pytest.raises(ValidationError):
        BacktestRequest(strategy="momentum_n", symbol="SPY", days=10)
    with pytest.raises(ValidationError):
        BacktestRequest(strategy="momentum_n", symbol="", days=504)
    # The gate's window is still valid.
    assert BacktestRequest(strategy="momentum_n", symbol="SPY", days=504).days == 504


def _panel_series(n: int = 400) -> pd.Series:
    index = pd.bdate_range("2024-01-02", periods=n)
    return pd.Series([100.0 * 1.001**i for i in range(n)], index=index)


def test_panel_strategy_runs_on_its_basket(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import universe

    series = _panel_series()
    monkeypatch.setattr(universe, "real_close_series", lambda key: series)

    result = service.run_backtest("xsec_momentum", {}, "UNIVERSE", 750)

    assert result["symbol"] == "UNIVERSE"
    assert result["source"] == "real"
    assert len(result["basket"]) == len(service.BASKETS["UNIVERSE"])
    assert result["params"]["lookback"] == 63  # defaults merged
    assert len(result["series"]["equity"]) == len(series)
    # A single-symbol request is read as "which basket", not as one ticker.
    assert service.run_backtest("xsec_momentum", {}, "KO", 750)["symbol"] == "UNIVERSE"


def test_panel_strategy_falls_back_to_synthetic_without_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import universe

    monkeypatch.setattr(universe, "real_close_series", lambda key: None)

    result = service.run_backtest("xsec_momentum", {}, "UNIVERSE", 300)

    assert result["source"] == "synthetic"
    assert "metrics" in result


def test_strategy_status_reports_review_and_tuned_params() -> None:
    from app.api.routes.backtest import strategies_status
    from app.db import get_session, init_db
    from app.db.models import StrategyState

    init_db("sqlite://")
    session = get_session()
    session.add(StrategyState(name="momentum_n", enabled=0, consecutive_failures=5,
                              last_score=0.2, note="avg deflated Sharpe 0.200",
                              params_json='{"lookback": 126}', updated_at=None))
    session.commit()
    session.close()

    rows = {row["id"]: row for row in strategies_status()["strategies"]}
    momentum = rows["momentum_n"]
    assert momentum["enabled"] is False
    assert momentum["reviewed"] is True
    assert momentum["tuned_params"] == {"lookback": 126}
    assert momentum["active_params"]["lookback"] == 126
    assert momentum["live"] is True
    # No closed trades in this database, so there is no live record to report
    # — which is not the same as a good one.
    assert momentum["live_record"] is None

    untouched = rows["rsi2_trend_reversal"]
    assert untouched["reviewed"] is False
    assert untouched["enabled"] is True
    assert rows["xsec_momentum"]["panel"] is True


def test_strategy_status_shows_the_bankroll_and_any_funded_challenger() -> None:
    """The dashboard says what a rule has left to stake, and the children it paid for."""
    from app.api.routes.backtest import strategies_status
    from app.db import get_session, init_db
    from app.db.models import StrategyState

    init_db("sqlite://")
    session = get_session()
    session.add(StrategyState(name="breakout", enabled=1, stake_r=12.0, dry_sessions=1))
    session.add(
        StrategyState(
            name="breakout#2",
            enabled=1,
            parent="breakout",
            stake_r=4.0,
            dry_sessions=0,
            note="funded by breakout: 4R of its own bankroll",
        )
    )
    session.commit()
    session.close()

    rows = {row["id"]: row for row in strategies_status()["strategies"]}

    assert rows["breakout"]["stake_r"] == 12.0
    assert rows["breakout"]["dry_sessions"] == 1
    assert rows["breakout"]["dead"] is False
    assert rows["breakout"]["parent"] is None
    # The challenger is a rule of its own, listed beside the parent it was paid for by.
    challenger = rows["breakout#2"]
    assert challenger["parent"] == "breakout"
    assert challenger["stake_r"] == 4.0
    assert challenger["live"] is True
    assert "challenger 2" in challenger["name"]


def test_default_window_matches_the_agent_gate() -> None:
    """BTST must sample the same window the gate judges, or it predicts nothing."""
    from app.schemas.backtest import BacktestRequest, OptimizationRequest
    from app.services import universe

    assert BacktestRequest().days == universe._HISTORY
    assert OptimizationRequest().days == universe._HISTORY
