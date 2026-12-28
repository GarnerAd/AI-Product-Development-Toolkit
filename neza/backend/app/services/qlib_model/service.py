"""Research-only cross-section model, trained by Microsoft qlib in its own venv.

qlib pulls in mlflow, jupyter and cvxpy — versions that fight the pins the API
runs on — so it lives in `backend/.venv-qlib` (`make qlib-venv`) and is reached
over a subprocess. This module is the whole boundary: it builds the panel from
the cached daily bars, writes it to CSV, runs `scripts/qlib_model.py` with that
interpreter, and reads back the `latest.json` the runner leaves behind.

Nothing here places, sizes or approves an order. The ranking is a research
instrument: the only way a candidate reaches the book is by clearing the
CPCV/PBO gate in `backtest/validation.py` on the same bars every other strategy
faces.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

import pandas as pd

from ...config import get_settings
from ..market_data import bars
from ..universe import MARKET_ETFS, UNIVERSE

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[3]
RUNNER = BACKEND_DIR.parent / "scripts" / "qlib_model.py"
DEFAULT_PYTHON = BACKEND_DIR / ".venv-qlib" / "bin" / "python"
DEFAULT_CACHE = BACKEND_DIR / ".cache" / "qlib"
INSTALL_HINT = "cd neza && make qlib-venv"
LATEST = "latest.json"
PANEL = "panel.csv"
# The walk-forward out-of-sample scores, one row per scored (date, symbol). The
# backtest's `qlib_rank` strategy reads this and nothing else from the model.
PREDICTIONS = "predictions.csv"
# Sessions a name needs before it is worth a row: Alpha158's longest window is
# 60 sessions and the label reaches 5 further, so anything shorter would only
# contribute NaN features and a shorter cross-section.
MIN_SESSIONS = 120

# The interpreter probe costs a subprocess (~1s), so its verdict is kept for
# the life of the process. Keyed by path because a test points QLIB_PYTHON at
# a fake interpreter.
_available_cache: dict[str, bool] = {}

# (path, mtime) -> the wide score panel. A refit replaces the file, so the mtime
# is what tells the cache to let go of the previous run's ranking.
_predictions_cache: dict[tuple[str, float], pd.DataFrame] = {}


class QlibUnavailable(RuntimeError):
    """qlib cannot run here — missing venv, failed import, or a failed run."""


class PanelTooThin(RuntimeError):
    """Too few names carry enough real bars to rank against each other."""


class NoPredictions(RuntimeError):
    """No walk-forward scores on disk, so there is no ranking to backtest."""


def python_path() -> Path:
    """The interpreter that has qlib in it (`QLIB_PYTHON` overrides the venv)."""
    configured = get_settings().qlib_python.strip()
    return Path(configured).expanduser() if configured else DEFAULT_PYTHON


def cache_dir() -> Path:
    """Where the panel, the bin store and `latest.json` live."""
    configured = get_settings().qlib_cache_dir.strip()
    return Path(configured).expanduser() if configured else DEFAULT_CACHE


def universe_symbols() -> list[str]:
    """The names the model ranks: the equity side of the tradable universe.

    Crypto is left out on purpose — seven pairs on a 24/7 tape are not a
    cross-section an equity-calibrated model can rank — and so are option
    contracts, which have their own short history.
    """
    return [symbol for symbol, _ in UNIVERSE + MARKET_ETFS]


def _env() -> dict[str, str]:
    env = dict(os.environ)
    # qlib pulls mlflow in on import, and mlflow prints an INFO advert about its
    # agent skills on every single invocation. It is not our output to show.
    env["MLFLOW_DISABLE_AGENT_HINT"] = "1"
    return env


def clear_cache() -> None:
    """Forget the interpreter probe (tests and an operator who just installed qlib)."""
    _available_cache.clear()
    _predictions_cache.clear()


def available() -> bool:
    """Can this install train? False with no venv, no import, or the switch off."""
    settings = get_settings()
    if not settings.qlib_enabled:
        return False
    interpreter = python_path()
    if not interpreter.exists():
        return False
    key = str(interpreter)
    if key not in _available_cache:
        try:
            probe = subprocess.run(
                [key, "-c", "import qlib, lightgbm"],
                capture_output=True,
                timeout=90,
                env=_env(),
            )
            _available_cache[key] = probe.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _available_cache[key] = False
    return _available_cache[key]


def note() -> str:
    """One line on why the tab cannot train, or "" when it can."""
    settings = get_settings()
    if not settings.qlib_enabled:
        return "The qlib model is switched off (QLIB_ENABLED=false)."
    interpreter = python_path()
    if not interpreter.exists():
        return (
            f"qlib is not installed: `{INSTALL_HINT}` builds {interpreter} with "
            "pyqlib and lightgbm."
        )
    if not available():
        return (
            f"{interpreter} exists but `import qlib` failed — "
            f"rebuild it with `{INSTALL_HINT}`."
        )
    return ""


def panel(symbols: list[str] | None = None) -> tuple[pd.DataFrame, list[str]]:
    """A long OHLCV frame for the symbols that have real bars, and the ones skipped."""
    names = symbols or universe_symbols()
    frames = bars.frames_for(names)
    parts: list[pd.DataFrame] = []
    skipped: list[str] = []
    for symbol in names:
        frame = frames.get(symbol)
        if frame is None or len(frame) < MIN_SESSIONS:
            skipped.append(symbol)
            continue
        trimmed = frame[["open", "high", "low", "close", "volume"]].dropna()
        if len(trimmed) < MIN_SESSIONS:
            skipped.append(symbol)
            continue
        trimmed = trimmed.copy()
        trimmed.index.name = "date"
        parts.append(trimmed.reset_index().assign(symbol=symbol))
    columns = ["symbol", "date", "open", "high", "low", "close", "volume"]
    if not parts:
        return pd.DataFrame(columns=columns), skipped
    combined = pd.concat(parts, ignore_index=True)
    combined["date"] = pd.to_datetime(combined["date"]).dt.strftime("%Y-%m-%d")
    return combined[columns].sort_values(["date", "symbol"]).reset_index(drop=True), skipped


def latest() -> dict | None:
    """The last result the runner wrote, or None when there is none yet."""
    path = cache_dir() / LATEST
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("qlib %s unreadable: %s", path, exc)
        return None


def predictions() -> pd.DataFrame:
    """The last run's walk-forward scores as a date × symbol panel.

    Raises `NoPredictions` rather than returning an empty frame: a backtest of
    an empty ranking would come out flat and be read as "the strategy sat in
    cash", which is a verdict, not a missing input.
    """
    path = cache_dir() / PREDICTIONS
    try:
        mtime = path.stat().st_mtime
    except OSError:
        raise NoPredictions(
            "no qlib scores to backtest yet — press Refit model on the Model tab first"
        ) from None
    key = (str(path), mtime)
    if key not in _predictions_cache:
        try:
            frame = pd.read_csv(path, parse_dates=["date"])
        except (OSError, ValueError) as exc:
            raise NoPredictions(f"{path} could not be read as a predictions table: {exc}") from exc
        if frame.empty or not {"date", "symbol", "pred"} <= set(frame.columns):
            raise NoPredictions(f"{path} is not a predictions table (date, symbol, pred)")
        wide = frame.pivot_table(index="date", columns="symbol", values="pred", aggfunc="last")
        # Only the file on disk now can be traded; keeping old runs would let a
        # stale ranking answer a backtest whose refit has since replaced it.
        _predictions_cache.clear()
        _predictions_cache[key] = wide.sort_index()
    return _predictions_cache[key]


def status() -> dict:
    """What the Model tab renders: can it train, and what did it say last time."""
    payload = latest()
    can_train = available()
    return {
        "ready": payload is not None,
        "available": can_train,
        "enabled": get_settings().qlib_enabled,
        "install": None if can_train else INSTALL_HINT,
        "note": note(),
        "universe": len(universe_symbols()),
        "result": payload,
    }


def run() -> dict:
    """Train now and return the payload the runner wrote.

    Synchronous on purpose: a walk-forward over ~40 names takes minutes, and a
    background job would need its own state machine to say "still going" — the
    screen can show a spinner on the request for exactly as long.
    """
    if not available():
        raise QlibUnavailable(note() or "qlib is not available in this install")
    settings = get_settings()
    frame, skipped = panel()
    names = int(frame["symbol"].nunique()) if not frame.empty else 0
    sessions = int(frame["date"].nunique()) if not frame.empty else 0
    if names < settings.qlib_min_names:
        raise PanelTooThin(
            f"only {names} of {len(universe_symbols())} names carry {MIN_SESSIONS}+ sessions of "
            f"real bars; the model needs {settings.qlib_min_names} to rank a cross-section"
        )

    out = cache_dir()
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / PANEL
    frame.to_csv(csv_path, index=False)
    started = time.time()
    try:
        proc = subprocess.run(
            [
                str(python_path()), str(RUNNER),
                "--csv", str(csv_path), "--out", str(out),
                "--horizon", str(settings.qlib_horizon_days),
                "--train-days", str(settings.qlib_train_days),
                "--retrain-every", str(settings.qlib_retrain_every),
                "--min-names", str(settings.qlib_min_names),
            ],
            capture_output=True,
            text=True,
            timeout=settings.qlib_timeout_seconds,
            cwd=str(BACKEND_DIR),
            env=_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise QlibUnavailable(
            f"the qlib run did not finish inside {settings.qlib_timeout_seconds:.0f}s"
        ) from exc
    logger.info(
        "qlib run finished rc=%s in %.0fs (%s names, %s sessions)",
        proc.returncode, time.time() - started, names, sessions,
    )
    if proc.returncode != 0:
        detail = _error_detail(proc)
        logger.warning("qlib run failed: %s", detail)
        raise QlibUnavailable(detail)

    payload = latest()
    if payload is None:
        raise QlibUnavailable("the qlib run exited cleanly but left no latest.json behind")
    payload["panel"] = {"symbols": names, "sessions": sessions, "skipped": skipped, "csv": PANEL}
    _stamp(payload)
    return payload


def _stamp(payload: dict) -> None:
    """Fold the panel notes into `latest.json` so the cached GET can show them."""
    path = cache_dir() / LATEST
    staging = path.with_suffix(".json.tmp")
    staging.write_text(json.dumps(payload))
    staging.replace(path)


def _error_detail(proc: subprocess.CompletedProcess) -> str:
    """The runner's own one-line error, or the last thing it said on stderr."""
    for line in reversed((proc.stderr or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            return line[:300]
        if isinstance(parsed, dict) and parsed.get("error"):
            return str(parsed["error"])[:300]
        return line[:300]
    return f"the qlib runner exited with status {proc.returncode}"
