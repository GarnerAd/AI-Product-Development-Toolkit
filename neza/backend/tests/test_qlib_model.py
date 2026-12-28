"""The qlib model: the runner's statistics, and the boundary the API keeps to it.

`scripts/qlib_model.py` holds the maths on purpose — it is the only file that
imports qlib, and the API has to be able to measure a ranking without qlib
installed. These tests pin both sides: the bin store round trip and the RankIC /
decile / top-k arithmetic on synthetic panels, then the service's guards (no
virtualenv, a thin universe, a run that fails, a run that hangs).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "qlib_model.py"


def _runner():
    """The runner as a module. Its top-level imports are stdlib/numpy/pandas."""
    spec = importlib.util.spec_from_file_location("qlib_model", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _panel(symbols=("AAA", "BBB", "CCC"), sessions=40, seed=1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=sessions).strftime("%Y-%m-%d")
    rows = []
    for symbol in symbols:
        close = 100 * np.cumprod(1 + rng.normal(0.0, 0.01, sessions))
        rows.append(
            pd.DataFrame(
                {
                    "symbol": symbol,
                    "date": dates,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": rng.integers(1000, 2000, sessions).astype(float),
                }
            )
        )
    return pd.concat(rows, ignore_index=True)


def _preds(signal: bool = True, dates: int = 3, names: int = 10) -> pd.DataFrame:
    """Predictions whose score is the forward return (or its mirror image)."""
    rows = []
    for d in range(dates):
        for i in range(names):
            fwd = (i - names / 2) / 1000.0
            rows.append(
                {
                    "date": pd.Timestamp(f"2024-01-{d + 1:02d}"),
                    "symbol": f"S{i}",
                    "pred": fwd if signal else -fwd,
                    "fwd": fwd,
                }
            )
    return pd.DataFrame(rows)


# --- bin store --------------------------------------------------------------


def test_bin_store_round_trips_the_panel(tmp_path: Path) -> None:
    runner = _runner()
    panel = _panel(symbols=("AAA", "BBB"), sessions=5)
    store = runner.write_bin_store(panel, tmp_path / "store")

    assert store["symbols"] == 2
    assert store["dates"] == 5
    calendar = (tmp_path / "store" / "calendars" / "day.txt").read_text().split()
    assert calendar == sorted(panel["date"].unique().tolist())

    instruments = (tmp_path / "store" / "instruments" / "all.txt").read_text().strip().splitlines()
    assert [line.split("\t")[0] for line in instruments] == ["AAA", "BBB"]

    raw = np.fromfile(tmp_path / "store" / "features" / "aaa" / "close.day.bin", dtype="<f4")
    expected = panel.loc[panel["symbol"] == "AAA", "close"].to_numpy(dtype="float32")
    assert raw[0] == pytest.approx(0.0)  # start offset into the calendar
    assert raw[1:] == pytest.approx(expected)


def test_bin_store_drops_crypto_pairs_it_cannot_path(tmp_path: Path) -> None:
    """A slash in a symbol would become a directory separator under features/."""
    runner = _runner()
    equity = _panel(symbols=("AAA",), sessions=3)
    crypto = equity.assign(symbol="BTC/USD")

    store = runner.write_bin_store(pd.concat([equity, crypto]), tmp_path / "store")
    assert store["symbols"] == 1

    with pytest.raises(runner.ModelError):
        runner.write_bin_store(crypto, tmp_path / "crypto")


def test_a_panel_missing_a_column_exits_with_a_one_line_error(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """`main` reports in the service's language (rc 2 + a JSON error), not a traceback."""
    runner = _runner()
    bad = tmp_path / "panel.csv"
    bad.write_text("symbol,date,close\nAAA,2024-01-02,10.0\n")

    assert runner.main(["--csv", str(bad), "--out", str(tmp_path / "out")]) == 2
    error = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert "missing columns" in error["error"]
    # A failed run leaves no result for the dashboard to read.
    assert not (tmp_path / "out" / "latest.json").exists()


# --- statistics -------------------------------------------------------------


def test_rank_ic_is_one_when_the_score_is_the_return() -> None:
    runner = _runner()
    perfect = runner.rank_ic(_preds(), min_names=5)
    assert np.allclose(perfect.to_numpy(), 1.0)

    inverted = runner.rank_ic(_preds(signal=False), min_names=5)
    assert np.allclose(inverted.to_numpy(), -1.0)


def test_rank_ic_skips_a_date_thinner_than_the_floor() -> None:
    runner = _runner()
    preds = _preds(dates=2, names=10)
    # A third date with four names: below a floor of eight, so it must not count.
    first = preds[preds["date"] == preds["date"].iloc[0]].head(4)
    thin = first.assign(date=pd.Timestamp("2024-01-09"))
    ic = runner.rank_ic(pd.concat([preds, thin]), min_names=8)
    assert len(ic) == 2
    assert pd.Timestamp("2024-01-09") not in ic.index


def test_ic_summary_carries_the_ratio_and_the_t_stat() -> None:
    runner = _runner()
    summary = runner.ic_summary(pd.Series([0.1, 0.2, 0.15, 0.05]))
    assert summary["mean"] == pytest.approx(0.125)
    assert summary["hit_rate"] == pytest.approx(1.0)
    assert summary["icir"] == pytest.approx(summary["mean"] / summary["std"], rel=1e-2)
    assert summary["t_stat"] == pytest.approx(summary["icir"] * 2, rel=1e-2)
    assert summary["n_dates"] == 4
    # One observation is not a distribution.
    assert runner.ic_summary(pd.Series([0.1]))["icir"] is None


def test_buckets_fill_every_decile_and_rank_by_score() -> None:
    runner = _runner()
    table = runner.bucket_frame(_preds())
    assert list(table.columns) == list(range(1, 11))
    # With the score equal to the return, the top bucket must beat the bottom.
    assert table[10].mean() > table[1].mean()
    profile = runner.decile_table(table)
    assert [row["bucket"] for row in profile] == list(range(1, 11))

    # A cross-section too thin to fill ten buckets is dropped, not squeezed.
    assert runner.bucket_frame(_preds(names=6)).empty


def test_top_k_beats_the_universe_when_the_ranking_is_right() -> None:
    runner = _runner()
    # _preds puts S9 at the top of the score, and of the return, on every date.
    scores = _preds(dates=12, names=10)
    frame = runner.top_k_frame(scores, k=2, step=1, benchmark="S9")
    assert len(frame) == 12
    # k=2 of 10 names: the two best scores are S9/S8, which is where the
    # highest forward returns are.
    assert frame["top_k"].mean() > frame["universe"].mean()
    assert frame["benchmark"].notna().all()

    # Sampling every `step` dates is what keeps overlapping labels from being
    # counted as independent periods.
    assert len(runner.top_k_frame(scores, k=2, step=5, benchmark="S9")) == 3


def test_curve_compounds_and_ignores_the_gaps() -> None:
    runner = _runner()
    assert runner.curve(pd.Series([0.1, -0.1, 0.0])) == pytest.approx([1.1, 0.99, 0.99])
    assert runner.curve(pd.Series([], dtype=float)) == []
    assert runner.annualised_sharpe(pd.Series([0.01, 0.02, 0.01]), step=5) is not None
    assert runner.annualised_sharpe(pd.Series([0.01, 0.01]), step=5) is None


def test_forward_returns_buy_at_the_next_close_not_tonights() -> None:
    """The label is `Ref($close,-h-1)/Ref($close,-1)-1`: next close in, h later."""
    runner = _runner()
    close = pd.DataFrame({"AAA": [100.0, 100.0, 110.0, 132.0, 132.0]})
    forward = runner._forward_returns(close, horizon=1)  # noqa: SLF001 - the convention under test
    # From the first close: buy at 100 (the next close), sell at 110 one later.
    assert forward["AAA"].iloc[0] == pytest.approx(0.10)
    # From the second: buy at 110 and sell at 132 — not the 32% a same-close
    # entry would have claimed.
    assert forward["AAA"].iloc[1] == pytest.approx(0.20)
    # Nothing to sell into once the tape ends: the last two rows are NaN, never 0.
    assert forward["AAA"].iloc[-1] != forward["AAA"].iloc[-1]


# --- the service boundary ---------------------------------------------------


@pytest.fixture
def configure(monkeypatch):
    """Repoint the service's settings and forget the interpreter probe."""
    from app.config import get_settings
    from app.services.qlib_model import service

    def apply(**env: str) -> None:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        service.clear_cache()

    yield apply
    monkeypatch.undo()
    get_settings.cache_clear()
    service.clear_cache()


def _fake_python(tmp_path: Path) -> Path:
    """A stand-in interpreter: exists, and answers the import probe with rc 0."""
    path = tmp_path / "python"
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def _frames(sessions: int = 130) -> pd.DataFrame:
    """An OHLCV frame shaped as `bars.frames_for` returns one: date index."""
    index = pd.bdate_range("2024-01-02", periods=sessions)
    close = pd.Series(100 + np.arange(sessions) * 0.1, index=index)
    return pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1000.0}, index=index
    )


def _ten() -> pd.DataFrame:
    """A panel with enough names to clear the default floor of eight."""
    return _panel(tuple(f"N{i}" for i in range(10)), 3)


def _ready(tmp_path: Path, configure, **extra: str) -> None:
    """Make `available()` true without qlib: a real file that exits 0."""
    configure(
        QLIB_PYTHON=str(_fake_python(tmp_path)),
        QLIB_CACHE_DIR=str(tmp_path / "cache"),
        **extra,
    )


def test_no_virtualenv_says_how_to_install(tmp_path: Path, configure) -> None:
    from app.services.qlib_model import service

    configure(QLIB_PYTHON=str(tmp_path / "missing" / "python"), QLIB_CACHE_DIR=str(tmp_path))
    assert service.available() is False
    assert "make qlib-venv" in service.note()

    status = service.status()
    assert status["ready"] is False
    assert status["available"] is False
    assert status["install"] == service.INSTALL_HINT
    assert status["result"] is None

    with pytest.raises(service.QlibUnavailable):
        service.run()


def test_the_switch_off_disables_the_model(tmp_path: Path, configure) -> None:
    from app.services.qlib_model import service

    configure(QLIB_ENABLED="false", QLIB_PYTHON=str(_fake_python(tmp_path)))
    assert service.available() is False
    assert "QLIB_ENABLED" in service.note()


def test_the_universe_is_equity_only(tmp_path: Path) -> None:
    from app.services.qlib_model import service

    symbols = service.universe_symbols()
    # Crypto pairs have a slash and a 24/7 tape: not a cross-section to rank.
    assert not [s for s in symbols if "/" in s]
    assert "SPY" in symbols


def test_panel_drops_names_without_enough_real_bars(tmp_path: Path, monkeypatch) -> None:
    from app.services.qlib_model import service

    frames = {"AAA": _frames(), "BBB": _frames(), "CCC": _frames(10)}
    monkeypatch.setattr(service.bars, "frames_for", lambda symbols, days=0: frames)
    frame, skipped = service.panel(["AAA", "BBB", "CCC", "DDD"])

    assert sorted(frame["symbol"].unique()) == ["AAA", "BBB"]
    assert skipped == ["CCC", "DDD"]
    assert list(frame.columns) == ["symbol", "date", "open", "high", "low", "close", "volume"]
    assert frame["date"].iloc[0] == "2024-01-02"  # plain dates, not timestamps


def test_a_thin_universe_never_starts_a_subprocess(tmp_path: Path, configure, monkeypatch) -> None:
    from app.services.qlib_model import service

    _ready(tmp_path, configure)
    assert service.available() is True  # the probe is cached, so run() will not re-probe

    def refuse(*args, **kwargs):
        raise AssertionError("the runner must not be started for a universe this thin")

    monkeypatch.setattr(service.subprocess, "run", refuse)
    monkeypatch.setattr(service, "panel", lambda symbols=None: (_panel(("AAA", "BBB"), 3), []))
    with pytest.raises(service.PanelTooThin) as excinfo:
        service.run()
    assert "8" in str(excinfo.value)  # the floor it fell short of


def test_a_run_stamps_the_panel_into_latest_json(tmp_path: Path, configure, monkeypatch) -> None:
    from app.services.qlib_model import service

    _ready(tmp_path, configure)
    assert service.available() is True
    monkeypatch.setattr(service, "panel", lambda symbols=None: (_ten(), ["CCC"]))

    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        out = Path(cmd[cmd.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "latest.json").write_text(
            json.dumps({"generated_at": "2026-01-01T00:00:00+00:00", "ranking": []})
        )
        return subprocess.CompletedProcess(cmd, 0, '{"symbols": 2}\n', "")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    payload = service.run()

    assert payload["panel"] == {
        "symbols": 10, "sessions": 3, "skipped": ["CCC"], "csv": "panel.csv",
    }
    # The panel is on disk beside latest.json, so a rerun can reuse what was written.
    csv_path = Path(seen["cmd"][seen["cmd"].index("--csv") + 1])
    assert csv_path.read_text().splitlines()[0] == "symbol,date,open,high,low,close,volume"
    # The runner was handed the settings, and mlflow's advert was silenced for it.
    assert seen["cmd"][seen["cmd"].index("--horizon") + 1] == "5"
    assert seen["kwargs"]["env"]["MLFLOW_DISABLE_AGENT_HINT"] == "1"
    # The stamp reached the file, so the cached GET can show the same panel notes.
    assert service.latest()["panel"]["skipped"] == ["CCC"]
    assert service.status()["ready"] is True


def test_a_failed_run_reports_the_runners_own_error(tmp_path: Path, configure, monkeypatch) -> None:
    from app.services.qlib_model import service

    _ready(tmp_path, configure)
    assert service.available() is True
    monkeypatch.setattr(service, "panel", lambda symbols=None: (_ten(), []))

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 2, "", 'mlflow noise\n{"error": "the store produced no labelled rows"}\n'
        )

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    with pytest.raises(service.QlibUnavailable) as excinfo:
        service.run()
    assert str(excinfo.value) == "the store produced no labelled rows"


def test_a_hung_run_times_out_with_the_configured_seconds(
    tmp_path: Path, configure, monkeypatch
) -> None:
    from app.services.qlib_model import service

    _ready(tmp_path, configure, QLIB_TIMEOUT_SECONDS="5")
    assert service.available() is True
    monkeypatch.setattr(service, "panel", lambda symbols=None: (_ten(), []))

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(service.subprocess, "run", hang)
    with pytest.raises(service.QlibUnavailable) as excinfo:
        service.run()
    assert "5s" in str(excinfo.value)


def test_a_clean_run_without_a_result_is_still_a_failure(
    tmp_path: Path, configure, monkeypatch
) -> None:
    from app.services.qlib_model import service

    _ready(tmp_path, configure)
    assert service.available() is True
    monkeypatch.setattr(service, "panel", lambda symbols=None: (_ten(), []))
    monkeypatch.setattr(
        service.subprocess, "run", lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, "", "")
    )
    with pytest.raises(service.QlibUnavailable) as excinfo:
        service.run()
    assert "latest.json" in str(excinfo.value)


def test_error_detail_falls_back_to_the_last_plain_stderr_line() -> None:
    from app.services.qlib_model import service

    proc = subprocess.CompletedProcess(["x"], 1, "", "line one\nValueError: bad panel\n\n")
    assert service._error_detail(proc) == "ValueError: bad panel"  # noqa: SLF001
    silent = subprocess.CompletedProcess(["x"], 3, "", "")
    assert "status 3" in service._error_detail(silent)  # noqa: SLF001


def test_latest_is_none_without_a_file(tmp_path: Path, configure) -> None:
    from app.services.qlib_model import service

    configure(QLIB_CACHE_DIR=str(tmp_path / "empty"), QLIB_PYTHON=str(tmp_path / "missing"))
    assert service.latest() is None
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "latest.json").write_text("{not json")
    assert service.latest() is None  # a truncated file reads as "no result", not a crash


# --- routes -----------------------------------------------------------------


def test_the_get_never_trains(monkeypatch) -> None:
    from app.api.routes import backtest

    payload = {
        "ready": False, "available": True, "install": None, "note": "", "universe": 40,
        "result": None,
    }
    monkeypatch.setattr(backtest.qlib_model_service, "status", lambda: payload)
    monkeypatch.setattr(
        backtest.qlib_model_service,
        "run",
        lambda: pytest.fail("GET /api/backtest/qlib must not start a training run"),
    )
    assert backtest.qlib_model() == payload


def test_the_run_route_maps_unavailable_to_503(monkeypatch) -> None:
    from fastapi import HTTPException

    from app.api.routes import backtest
    from app.services.qlib_model import service

    def unavailable():
        raise service.QlibUnavailable("make qlib-venv")

    monkeypatch.setattr(backtest.qlib_model_service, "run", unavailable)
    with pytest.raises(HTTPException) as excinfo:
        backtest.qlib_model_run()
    assert excinfo.value.status_code == 503
    assert "make qlib-venv" in excinfo.value.detail


def test_the_run_route_maps_a_thin_universe_to_422(monkeypatch) -> None:
    from fastapi import HTTPException

    from app.api.routes import backtest
    from app.services.qlib_model import service

    def thin():
        raise service.PanelTooThin("only 3 names")

    monkeypatch.setattr(backtest.qlib_model_service, "run", thin)
    with pytest.raises(HTTPException) as excinfo:
        backtest.qlib_model_run()
    assert excinfo.value.status_code == 422
    assert "only 3 names" in excinfo.value.detail


def test_the_runner_file_is_where_the_service_thinks_it_is() -> None:
    from app.services.qlib_model import service

    # A moved script would otherwise show up as a mysterious 503 at runtime.
    assert service.RUNNER == RUNNER
    assert service.RUNNER.exists()


