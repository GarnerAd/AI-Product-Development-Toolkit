"""Unit tests for the strategy trial ledger (`services.backtest.trials`)."""
from __future__ import annotations

import pandas as pd
import pytest

from app.api.routes import backtest as backtest_routes
from app.db import get_session, init_db
from app.db.models import StrategyTrial
from app.services import self_improvement as si
from app.services.backtest import trials
from app.services.backtest.gate import GateResult


@pytest.fixture(autouse=True)
def _in_memory_db() -> None:
    init_db("sqlite://")
    yield


def _series(n: int = 400, start: str = "2024-01-02") -> pd.Series:
    index = pd.bdate_range(start, periods=n)
    return pd.Series([100.0 + 0.05 * i for i in range(n)], index=index)


def _result(score: float = 0.4, passed: bool = False, source: str = "real") -> GateResult:
    return GateResult(
        passed=passed,
        sharpe=score,
        deflated_sharpe=score,
        dsr=0.99 if passed else 0.1,
        max_drawdown=-0.02,
        trades=10,
        oos_sharpe=score,
        reasons=[] if passed else ["gate: deflated Sharpe 0.40 < 1.00 bar"],
        source=source,
    )


def test_params_hash_ignores_key_order_and_distinguishes_values() -> None:
    a = trials.params_hash({"lookback": 252, "zscore": 2.0})
    b = trials.params_hash({"zscore": 2.0, "lookback": 252})
    assert a == b
    assert len(a) == 12
    assert a != trials.params_hash({"lookback": 126, "zscore": 2.0})


def test_record_persists_the_verdict_and_its_reasons() -> None:
    series = _series()
    saved = trials.record(
        "momentum_n",
        {"lookback": 252},
        _result(),
        scope="AAPL",
        index=series.index,
        n_candidates=3,
        origin="nightly",
    )

    assert saved.id is not None
    session = get_session()
    row = session.get(StrategyTrial, saved.id)
    session.close()
    assert row.strategy_id == "momentum_n"
    assert row.params_hash == trials.params_hash({"lookback": 252})
    assert row.scope == "AAPL"
    assert row.n_bars == len(series)
    assert row.data_end == series.index[-1].date().isoformat()
    assert row.passed == 0
    assert row.n_candidates == 3
    assert row.origin == "nightly"
    assert row.source == "real"
    assert "deflated Sharpe" in row.reasons_json


def test_seen_matches_the_four_tuple_and_a_new_bar_is_a_new_trial() -> None:
    series = _series()
    end = trials.data_end(series.index)
    params = {"lookback": 252}
    trials.record("momentum_n", params, _result(), scope="AAPL", index=series.index)

    assert trials.seen("momentum_n", params, "AAPL", end) is not None
    # Same params on a later bar: a new trial, not a repeat.
    assert trials.data_end(_series(405).index) != end
    assert trials.seen("momentum_n", params, "AAPL", trials.data_end(_series(405).index)) is None
    # Different params, scope or strategy are different trials too.
    assert trials.seen("momentum_n", {"lookback": 126}, "AAPL", end) is None
    assert trials.seen("momentum_n", params, "MSFT", end) is None
    assert trials.seen("breakout", params, "AAPL", end) is None


def test_history_is_newest_first_filterable_and_limited() -> None:
    series = _series()
    for score in (0.1, 0.2, 0.3):
        trials.record("momentum_n", {"lookback": 252}, _result(score=score), scope="AAPL", index=series.index)
    trials.record("breakout", {"lookback": 20}, _result(score=0.9), scope="BTC/USD", index=series.index)

    everything = trials.history()
    assert [t["deflated_sharpe"] for t in everything] == [0.9, 0.3, 0.2, 0.1]
    assert len(trials.history(limit=2)) == 2

    momentum = trials.history("momentum_n")
    assert {t["strategy_id"] for t in momentum} == {"momentum_n"}
    assert momentum[0]["deflated_sharpe"] == 0.3
    assert momentum[0]["params"] == {"lookback": 252}


def _patch_nightly(monkeypatch: pytest.MonkeyPatch, series: pd.Series | None = None) -> None:
    """Real-bars stub + stub gate, so nightly_review runs offline."""
    from app.services import universe

    payload = series if series is not None else _series()
    monkeypatch.setattr(universe, "real_close_series", lambda key: payload)

    class StubGate:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def evaluate(self, strategy_id, params, close, benchmark, n_candidates=1, *, symbol=None, source="real"):
            return _result(score=0.4)

        def evaluate_panel(self, strategy_id, params, closes, benchmark, n_candidates=1, *, source="real"):
            return _result(score=0.6)

    monkeypatch.setattr(si, "BacktestGate", StubGate)


def test_nightly_review_files_every_verdict_in_the_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_nightly(monkeypatch)

    si.nightly_review()

    session = get_session()
    rows = session.query(StrategyTrial).all()
    session.close()
    assert rows, "nightly review wrote nothing to the trial ledger"
    assert {r.origin for r in rows} == {"nightly"}
    assert all(r.source == "real" for r in rows)

    # Single-symbol strategies file one row per symbol; panel strategies one
    # row per basket, labelled the way the sweep labels them.
    momentum = [r for r in rows if r.strategy_id == "momentum_n"]
    assert momentum and all("/" not in r.scope for r in momentum)
    panels = [r for r in rows if r.scope.startswith("basket:")]
    assert panels and {r.strategy_id for r in panels} >= {"pairs_statarb"}
    assert all(r.scope in {"basket:UNIVERSE", "basket:CRYPTO"} for r in panels)
    assert all(r.reasons_json for r in rows)  # the rejection text survives


def test_summary_and_status_expose_the_ledger() -> None:
    series = _series()
    trials.record("momentum_n", {"lookback": 252}, _result(score=0.7), scope="AAPL", index=series.index)
    trials.record("momentum_n", {"lookback": 126}, _result(score=0.2), scope="MSFT", index=series.index)
    # A synthetic verdict is not evidence and must not count.
    trials.record("momentum_n", {"lookback": 20}, _result(score=9.9, source="synthetic"),
                  scope="AAPL", index=series.index)

    summary = trials.summary_by_strategy()
    assert summary["momentum_n"]["attempts"] == 2
    assert summary["momentum_n"]["best_deflated_sharpe"] == 0.7
    assert summary["momentum_n"]["last_trial_at"] is not None

    payload = backtest_routes.strategies_status()
    row = next(s for s in payload["strategies"] if s["id"] == "momentum_n")
    assert row["attempts"] == 2
    assert row["best_deflated_sharpe"] == 0.7
    untouched = next(s for s in payload["strategies"] if s["id"] == "breakout")
    assert untouched["attempts"] == 0 and untouched["best_deflated_sharpe"] is None

    history = backtest_routes.strategies_history(strategy="momentum_n", limit=2)
    assert [t["deflated_sharpe"] for t in history["trials"]] == [9.9, 0.2]
    assert history["trials"][-1]["reasons"]


def test_sweep_remember_does_not_file_the_same_trial_twice() -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "strategy_sweep.py"
    spec = importlib.util.spec_from_file_location("strategy_sweep", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    series = _series()
    params = {"lookback": 252}
    session = get_session()
    for _ in range(2):  # a sweep re-run on identical bars
        module._remember(session, "momentum_n", params, _result(), scope="AAPL", index=series.index)
    session.commit()
    count = session.query(StrategyTrial).filter(StrategyTrial.origin == "sweep").count()
    session.close()
    assert count == 1
