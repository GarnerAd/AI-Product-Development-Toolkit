"""The qlib ranking as a backtest strategy: research only, never proposable.

The strategy trades the walk-forward scores the Model tab's refit leaves in
`predictions.csv`. These tests pin what makes that honest — a score dated t is
acted on at t+1, a session with no score holds cash, a negative score is not a
reason to be long — and the fence around it: the entry is `live: False` so no
agent can propose it, and the nightly review and weekly sweep skip it.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import strategies

RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "qlib_model.py"
NAMES = ("AAA", "BBB", "CCC", "DDD")


def _runner():
    """The runner as a module. Its top-level imports are stdlib/numpy/pandas."""
    spec = importlib.util.spec_from_file_location("qlib_model", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dates(n: int = 40) -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-02", periods=n)


def _closes(n: int = 40, names: tuple[str, ...] = NAMES) -> dict[str, pd.Series]:
    index = _dates(n)
    return {name: pd.Series(np.linspace(100.0, 120.0, n), index=index) for name in names}


@pytest.fixture
def scores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Repoint the qlib cache at a tmp dir and let a test write scores into it.

    The write goes through the runner's own writer, so the tests exercise the
    real file format rather than a frame the strategy is handed directly. The
    mtime is nudged each time: the service caches by (path, mtime), and two
    writes inside one filesystem tick would otherwise look like one file.
    """
    from app.config import get_settings
    from app.services.qlib_model import service

    monkeypatch.setenv("QLIB_CACHE_DIR", str(tmp_path))
    get_settings.cache_clear()
    service.clear_cache()
    written = {"n": 0}

    def write(frame: pd.DataFrame) -> pd.DataFrame:
        long = frame.stack().rename("pred").reset_index()
        long.columns = ["date", "symbol", "pred"]
        path = _runner().write_predictions(long, tmp_path / "predictions.csv")
        written["n"] += 1
        stamp = path.stat().st_mtime + written["n"] * 10.0
        os.utime(path, (stamp, stamp))
        return frame

    yield write
    get_settings.cache_clear()
    service.clear_cache()


def _flat(n: int, value: float, names: tuple[str, ...] = NAMES) -> pd.DataFrame:
    """One score per name on every session."""
    return pd.DataFrame(value, index=_dates(n), columns=list(names))


# --- the file the backtest reads --------------------------------------------


def test_the_runner_writes_the_scores_the_backtest_reads(tmp_path: Path) -> None:
    runner = _runner()
    preds = pd.DataFrame(
        {
            "date": [pd.Timestamp("2024-01-03"), pd.Timestamp("2024-01-02")],
            "symbol": ["BBB", "AAA"],
            "pred": [0.0123456, -0.5],
        }
    )
    path = runner.write_predictions(preds, tmp_path / "predictions.csv")

    assert path.read_text().splitlines() == [
        "date,symbol,pred",
        "2024-01-02,AAA,-0.5",
        "2024-01-03,BBB,0.012346",
    ]
    # Through a temp file, like latest.json: no half-written table left behind.
    assert not (tmp_path / "predictions.csv.tmp").exists()


def test_a_missing_score_file_is_a_missing_input_not_an_empty_ranking(scores) -> None:
    from app.services.qlib_model import service

    with pytest.raises(service.NoPredictions) as excinfo:
        service.predictions()
    assert "Refit model on the Model tab" in str(excinfo.value)


def test_scores_pivot_to_a_date_by_symbol_panel(scores) -> None:
    from app.services.qlib_model import service

    frame = pd.DataFrame([[0.1, 0.2], [-0.3, 0.4]], index=_dates(2), columns=["AAA", "BBB"])
    scores(frame)
    wide = service.predictions()

    assert list(wide.columns) == ["AAA", "BBB"]
    assert wide.loc[pd.Timestamp("2024-01-03"), "BBB"] == pytest.approx(0.4)


def test_a_refit_replaces_the_ranking_the_cache_hands_back(scores) -> None:
    from app.services.qlib_model import service

    scores(pd.DataFrame([[0.5, 0.1]], index=_dates(1), columns=["AAA", "BBB"]))
    assert service.predictions()["AAA"].iloc[0] == pytest.approx(0.5)

    scores(pd.DataFrame([[-0.2, 0.9]], index=_dates(1), columns=["AAA", "BBB"]))
    assert service.predictions()["AAA"].iloc[0] == pytest.approx(-0.2)


def test_a_file_that_is_not_a_predictions_table_is_refused(scores, tmp_path: Path) -> None:
    from app.services.qlib_model import service

    (tmp_path / "predictions.csv").write_text("date,symbol\n2024-01-02,AAA\n")
    with pytest.raises(service.NoPredictions) as excinfo:
        service.predictions()
    assert "predictions table" in str(excinfo.value)


# --- the strategy's book ----------------------------------------------------


def test_the_top_k_are_held_equal_weight_between_rebalances(scores) -> None:
    closes = _closes(40)
    frame = pd.DataFrame({"AAA": 0.4, "BBB": 0.3, "CCC": 0.2, "DDD": 0.1}, index=_dates(40))
    scores(frame)
    weights = strategies.qlib_rank(closes, {"top_k": 2, "rebalance_days": 5})

    book = weights.iloc[5]
    assert book["AAA"] == pytest.approx(0.5)
    assert book["BBB"] == pytest.approx(0.5)
    assert book["CCC"] == 0.0 and book["DDD"] == 0.0
    # Carried between rebalances rather than held for one day in five.
    assert np.allclose(weights.iloc[6:10].sum(axis=1).to_numpy(), 1.0)
    # Row 0 has no score yet (the first score is only actionable a session on),
    # so the first book waits for the next rebalance bar.
    assert weights.iloc[:5].abs().sum().sum() == 0.0


def test_a_session_with_no_score_is_cash(scores) -> None:
    closes = _closes(40)
    frame = _flat(40, 0.3)
    frame.iloc[:20] = np.nan  # the walk-forward folds start at row 20
    scores(frame)
    weights = strategies.qlib_rank(closes, {"top_k": 2, "rebalance_days": 5})

    # Rows 0-19 have no score; row 20 can only act on row 19's, which is empty,
    # so the first book is the rebalance bar after the scores appear (row 25).
    assert weights.iloc[:25].abs().sum().sum() == 0.0
    assert weights.iloc[25].sum() == pytest.approx(1.0)


def test_a_negative_score_is_not_a_reason_to_be_long(scores) -> None:
    closes = _closes(40)
    scores(_flat(40, -0.05))
    weights = strategies.qlib_rank(closes, {"top_k": 2, "rebalance_days": 5})
    assert weights.abs().sum().sum() == 0.0


def test_a_score_is_acted_on_one_session_later(scores) -> None:
    """The model's label measures from the next close, so the book must too."""
    closes = _closes(30)
    scores(_flat(30, 0.1))
    weights = strategies.qlib_rank(closes, {"top_k": 1, "rebalance_days": 1})

    assert weights.iloc[0].abs().sum() == 0.0  # nothing scored before row 0
    assert weights.iloc[1]["AAA"] == pytest.approx(1.0)


def test_a_later_score_cannot_change_an_earlier_weight(scores) -> None:
    closes = _closes(30)
    base = _flat(30, 0.1)
    scores(base)
    first = strategies.qlib_rank(closes, {"top_k": 1, "rebalance_days": 1})

    later = base.copy()
    later.iloc[20:] = -0.9  # the model only turns bearish from row 20 on
    scores(later)
    second = strategies.qlib_rank(closes, {"top_k": 1, "rebalance_days": 1})

    assert first.iloc[:21].equals(second.iloc[:21])
    assert second.iloc[21].abs().sum() == 0.0  # cash once the forecast is negative


def test_the_top_k_is_capped_by_the_names_that_score(scores) -> None:
    closes = _closes(30, names=("AAA", "BBB"))
    scores(pd.DataFrame({"AAA": 0.4, "BBB": 0.3}, index=_dates(30)))
    weights = strategies.qlib_rank(closes, {"top_k": 5, "rebalance_days": 5})
    assert weights.iloc[5].sum() == pytest.approx(1.0)


# --- the fence --------------------------------------------------------------


def test_the_rule_is_research_only_and_never_proposable() -> None:
    spec = strategies.STRATEGIES["qlib_rank"]
    assert spec["panel"] is True
    assert spec["research"] is True
    assert spec["live"] is False
    # The strategy agent's panel proposer reads only rules that are both.
    assert not (spec.get("panel") and spec.get("live"))
    assert strategies.get_strategy("qlib_rank") is spec


def test_the_nightly_review_never_scores_the_research_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db import init_db
    from app.services import self_improvement as si
    from app.services import universe

    init_db("sqlite://")
    monkeypatch.setattr(universe, "real_close_series", lambda key: None)

    report = si.nightly_review()
    assert report["reviewed"], "the review still reviews the other rules"
    assert "qlib_rank" not in {row["strategy"] for row in report["reviewed"]}


def test_the_weekly_sweep_never_tunes_the_research_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db import init_db
    from app.services import self_improvement as si
    from app.services import universe

    init_db("sqlite://")
    monkeypatch.setattr(universe, "real_close_series", lambda key: None)

    out = si.weekly_proposals()
    assert "qlib_rank" not in {p["strategy"] for p in out["proposals"]}


# --- through the engine and the route ---------------------------------------


def _panel(monkeypatch: pytest.MonkeyPatch, closes: dict[str, pd.Series]) -> None:
    """Serve the backtest service a tiny synthetic basket instead of real bars."""
    from app.services.backtest import service as bt

    monkeypatch.setattr(
        bt, "_panel_data", lambda basket, days: (closes, closes["AAA"], "synthetic")
    )


def test_the_ranking_runs_through_the_engine(scores, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.backtest import service as bt

    closes = _closes(60)
    scores(pd.DataFrame({"AAA": 0.4, "BBB": 0.3, "CCC": 0.2, "DDD": 0.1}, index=_dates(60)))
    _panel(monkeypatch, closes)

    result = bt.run_backtest("qlib_rank", {}, "UNIVERSE", 750)

    assert result["symbol"] == "UNIVERSE"
    assert result["basket"] == list(NAMES)
    assert result["metrics"]["trades"] > 0
    # The first score can only be acted on a session later, i.e. the second
    # rebalance bar of a 5-session cycle.
    assert result["config"]["first_signal_bar"] == 5


def test_a_bearish_model_never_goes_long(scores, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.backtest import service as bt

    closes = _closes(60)
    scores(_flat(60, -0.2))
    _panel(monkeypatch, closes)

    result = bt.run_backtest("qlib_rank", {}, "UNIVERSE", 750)

    assert result["metrics"]["trades"] == 0
    assert result["metrics"]["final_equity"] == pytest.approx(result["metrics"]["initial_capital"])


def test_a_run_without_scores_is_a_422_with_the_way_out(
    scores, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    from app.api.routes import backtest
    from app.schemas.backtest import BacktestRequest, OptimizationRequest

    _panel(monkeypatch, _closes(60))

    with pytest.raises(HTTPException) as run_exc:
        backtest.run(BacktestRequest(strategy="qlib_rank", symbol="UNIVERSE"))
    assert run_exc.value.status_code == 422
    assert "Refit model" in run_exc.value.detail

    with pytest.raises(HTTPException) as opt_exc:
        backtest.optimize(OptimizationRequest(strategy="qlib_rank", symbol="UNIVERSE"))
    assert opt_exc.value.status_code == 422
