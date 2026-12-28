#!/usr/bin/env python3
"""Train a research-only cross-section model through Microsoft qlib.

Run this with the qlib virtualenv (`make qlib-venv` builds backend/.venv-qlib):
qlib's dependency list would fight the pins the API runs on, so the API never
imports it and shells out to this file instead.

    backend/.venv-qlib/bin/python ../scripts/qlib_model.py \
        --csv .cache/qlib/panel.csv --out .cache/qlib

It writes a qlib bin store from the CSV (calendars + per-field `.day.bin`
files), loads the Alpha158 feature set, fits LightGBM walk-forward over the
panel and writes `latest.json` next to the store, plus `predictions.csv` — the
walk-forward out-of-sample scores, which the backtest's `qlib_rank` strategy
may trade on because a date's score never saw that date.

Nothing here sizes or places an order. The panel is ~40 names over ~3.4 years,
which is thin for a learner built on 158 features: a RankIC near zero is the
expected result, and the only promotion path is the CPCV/PBO gate in
`app/services/backtest/validation.py`, on the same bars every other strategy
faces.

The statistics (`rank_ic`, `ic_summary`, `bucket_frame`, `top_k_frame`,
`curve`) are plain pandas and importable on their own — the API's tests use
them on synthetic panels without qlib installed.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

# The OHLCV fields qlib's Alpha158 reads. `factor` and `vwap` are absent on
# purpose: Alpaca bars are already split-adjusted (factor = 1 everywhere) and
# carry no VWAP, and the few features that need `$vwap` come out NaN — which
# LightGBM handles natively rather than throwing.
FIELDS = ("open", "high", "low", "close", "volume")
BUCKETS = 10
# LightGBM settings held on purpose small: ~40 names per date will not support
# a deep tree, and heavy regularisation is the only thing standing between this
# and memorising the panel.
LGB_PARAMS = {
    "n_estimators": 300,
    "learning_rate": 0.03,
    "num_leaves": 15,
    "min_child_samples": 40,
    "subsample": 0.8,
    "subsample_freq": 1,
    "colsample_bytree": 0.7,
    "reg_lambda": 1.0,
    "random_state": 7,
    "n_jobs": 1,
    "verbose": -1,
}
DISCLAIMER = (
    "Research only. This ranking never sizes or places an order; a candidate "
    "still has to clear the CPCV/PBO gate before it trades."
)


class ModelError(RuntimeError):
    """A condition the caller should surface as a message, not a traceback."""


# --------------------------------------------------------------------------
# qlib bin store
# --------------------------------------------------------------------------


def write_bin_store(panel: pd.DataFrame, root: Path) -> dict:
    """Write a long OHLCV panel as a qlib bin store and describe what landed.

    The layout is qlib's `.bin` format (`qlib/data/storage/file_storage.py`):
    `calendars/day.txt` one date per line, `instruments/all.txt` a
    `SYMBOL<TAB>start<TAB>end` line per name, and
    `features/<symbol>/<field>.day.bin` a float32 array whose first element is
    the symbol's start offset into the calendar followed by the values.
    """
    frame = panel.copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame = frame[~frame["symbol"].str.contains("/", regex=False)]
    if frame.empty:
        raise ModelError("no usable symbols in the panel (crypto pairs are excluded)")

    if root.exists():
        shutil.rmtree(root)
    (root / "calendars").mkdir(parents=True)
    (root / "instruments").mkdir(parents=True)

    dates = sorted(frame["date"].unique())
    index = {date: i for i, date in enumerate(dates)}
    (root / "calendars" / "day.txt").write_text("\n".join(dates) + "\n")

    instruments: list[str] = []
    for symbol, group in frame.groupby("symbol"):
        group = group.sort_values("date")
        symbol_dir = root / "features" / symbol.lower()
        symbol_dir.mkdir(parents=True, exist_ok=True)
        start = index[group["date"].iloc[0]]
        for field in FIELDS:
            values = group[field].to_numpy(dtype="float32")
            header = np.array([start], dtype="<f")
            np.hstack([header, values]).astype("<f").tofile(symbol_dir / f"{field}.day.bin")
        instruments.append(f"{symbol}\t{group['date'].iloc[0]}\t{group['date'].iloc[-1]}")

    (root / "instruments" / "all.txt").write_text("\n".join(instruments) + "\n")
    return {
        "path": str(root),
        "symbols": len(instruments),
        "dates": len(dates),
        "start": dates[0],
        "end": dates[-1],
        "rows": int(len(frame)),
    }


def write_predictions(preds: pd.DataFrame, path: Path) -> Path:
    """Write the walk-forward out-of-sample scores a backtest may trade on.

    One row per scored (date, symbol): the score the model produced on that
    session from a fit that never saw it. That is what makes a ranking
    backtest an out-of-sample test rather than a history lesson — the strategy
    is allowed to read a date's own row and nothing later. Written through a
    temp file, like `latest.json`, so a reader never catches half a table.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = preds[["date", "symbol", "pred"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out["pred"] = out["pred"].astype(float).round(6)
    out = out.sort_values(["date", "symbol"])
    staging = path.with_suffix(path.suffix + ".tmp")
    out.to_csv(staging, index=False)
    staging.replace(path)
    return path


# --------------------------------------------------------------------------
# statistics on the out-of-sample panel
# --------------------------------------------------------------------------


def rank_ic(preds: pd.DataFrame, min_names: int) -> pd.Series:
    """Spearman correlation between score and forward return, one value a date."""
    out: dict = {}
    for date, group in preds.dropna(subset=["pred", "fwd"]).groupby("date", sort=True):
        if len(group) < min_names:
            continue
        corr = group["pred"].rank().corr(group["fwd"].rank())
        if pd.notna(corr):
            out[date] = float(corr)
    return pd.Series(out, dtype=float)


def ic_summary(ic: pd.Series) -> dict:
    """Mean IC, its standard deviation, the ratio, the hit rate and a t-stat."""
    n = int(ic.count())
    if n < 2:
        return {
            "mean": None, "std": None, "icir": None, "hit_rate": None, "t_stat": None, "n_dates": n,
        }
    mean = float(ic.mean())
    std = float(ic.std(ddof=1))
    icir = mean / std if std > 0 else None
    return {
        "mean": round(mean, 4),
        "std": round(std, 4),
        "icir": round(icir, 3) if icir is not None else None,
        "hit_rate": round(float((ic > 0).mean()), 3),
        "t_stat": round(icir * math.sqrt(n), 2) if icir is not None else None,
        "n_dates": n,
    }


def bucket_frame(preds: pd.DataFrame, buckets: int = BUCKETS) -> pd.DataFrame:
    """Mean forward return per predicted bucket, bucketed within each date.

    Columns are `1..buckets` where 1 is the lowest score. Buckets are assigned
    by rank rather than by value so a thin cross-section still fills every
    bucket and ties cannot collapse two of them.
    """
    rows: list[dict] = []
    for date, group in preds.dropna(subset=["pred", "fwd"]).groupby("date", sort=True):
        if len(group) < buckets:
            continue
        rank = group["pred"].rank(method="first")
        bucket = np.floor((rank - 1) * buckets / len(group)).astype(int) + 1
        for key, value in group.groupby(bucket)["fwd"].mean().items():
            rows.append({"date": date, "bucket": int(key), "fwd": float(value)})
    if not rows:
        return pd.DataFrame(columns=range(1, buckets + 1))
    table = pd.DataFrame(rows).pivot(index="date", columns="bucket", values="fwd")
    return table.sort_index().reindex(columns=range(1, buckets + 1))


def decile_table(table: pd.DataFrame) -> list[dict]:
    """The averaged bucket profile, lowest score first."""
    if table.empty:
        return []
    means = table.mean()
    return [
        {"bucket": int(bucket), "mean_fwd": round(float(value), 5)}
        for bucket, value in means.items()
        if pd.notna(value)
    ]


def top_k_frame(preds: pd.DataFrame, k: int, step: int, benchmark: str) -> pd.DataFrame:
    """Equal-weight the `k` best-scoring names, sampled every `step` dates.

    Sampling every `step` dates is what keeps overlapping `horizon`-day labels
    from being counted as independent observations.
    """
    frame = preds.dropna(subset=["pred", "fwd"])
    dates = sorted(frame["date"].unique())[:: max(1, step)]
    rows: list[dict] = []
    for date in dates:
        group = frame[frame["date"] == date]
        if len(group) < max(2 * k, k + 1):
            continue
        ranked = group.sort_values("pred", ascending=False)
        bench = group.loc[group["symbol"] == benchmark, "fwd"]
        rows.append(
            {
                "date": date,
                "top_k": float(ranked["fwd"].head(k).mean()),
                "universe": float(group["fwd"].mean()),
                "benchmark": float(bench.iloc[0]) if len(bench) else float("nan"),
            }
        )
    columns = ["date", "top_k", "universe", "benchmark"]
    return pd.DataFrame(rows, columns=columns) if rows else pd.DataFrame(columns=columns)


def curve(returns: pd.Series) -> list[float]:
    """Growth of one unit through a return series, rounded for the wire."""
    if len(returns) == 0:
        return []
    return [round(float(value), 4) for value in (1 + returns.fillna(0)).cumprod().to_numpy()]


def annualised_sharpe(returns: pd.Series, step: int) -> float | None:
    """Sharpe of a per-period return series whose periods are `step` sessions."""
    clean = returns.dropna()
    if len(clean) < 3 or float(clean.std(ddof=1)) == 0:
        return None
    return float(clean.mean() / clean.std(ddof=1) * math.sqrt(252 / max(1, step)))


# --------------------------------------------------------------------------
# the model
# --------------------------------------------------------------------------


def _day(value) -> str:
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(float(value), digits)


def _forward_returns(close: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """Buy at the next close and sell `horizon` sessions later — the label's view."""
    return close.shift(-(horizon + 1)) / close.shift(-1) - 1


def _with_forward(preds: pd.DataFrame, forward: pd.DataFrame) -> pd.DataFrame:
    """Attach a second forward-return column to the predictions by (date, symbol)."""
    long = forward.stack().rename("fwd").reset_index()
    long.columns = ["date", "symbol", "fwd"]
    return preds[["date", "symbol", "pred"]].merge(long, on=["date", "symbol"], how="inner")


def train(
    store: Path,
    *,
    horizon: int,
    train_days: int,
    retrain_every: int,
    min_names: int,
    benchmark: str = "SPY",
    top_k: int = 5,
    predictions_csv: Path | None = None,
) -> dict:
    """Fit LightGBM walk-forward on qlib's Alpha158 features and measure it.

    Refits every `retrain_every` sessions on the trailing `train_days` and only
    ever scores sessions that come after the fit, so nothing in the metrics saw
    its own training rows.
    """
    import lightgbm as lgb
    import qlib
    from qlib.constant import REG_US

    qlib.init(
        provider_uri=str(store),
        region=REG_US,
        expression_cache=None,
        dataset_cache=None,
        kernels=1,
        logging_level=40,  # warnings only: qlib's per-expression INFO chatter drowns a run log
    )
    from qlib.contrib.data.handler import Alpha158
    from qlib.data import D

    calendar = (Path(store) / "calendars" / "day.txt").read_text().split()
    start, end = calendar[0], calendar[-1]

    # Alpha158 with no processors: the raw 158 features and the raw forward
    # return as the label, so RankIC is measured in returns rather than in the
    # cross-sectionally z-scored units qlib's default label processors produce.
    handler = Alpha158(
        instruments="all",
        start_time=start,
        end_time=end,
        fit_start_time=None,
        fit_end_time=None,
        infer_processors=[],
        learn_processors=[],
        label=([f"Ref($close, -{horizon + 1})/Ref($close, -1) - 1"], ["LABEL0"]),
    )
    frame = handler.fetch(col_set="feature")
    frame = frame.assign(label=handler.fetch(col_set="label")["LABEL0"])
    frame = frame.dropna(subset=["label"])
    frame = frame.reset_index().rename(columns={"instrument": "symbol", "datetime": "date"})
    if frame.empty:
        raise ModelError("the store produced no labelled rows")

    dates = np.sort(frame["date"].unique())
    if len(dates) <= train_days + horizon:
        raise ModelError(
            f"{len(dates)} sessions is not enough for a {train_days}-session training window"
        )

    feature_cols = [c for c in frame.columns if c not in ("symbol", "date", "label")]
    column_of_date = frame["date"].to_numpy()
    folds: list[pd.DataFrame] = []
    model = None
    for i in range(train_days, len(dates), max(1, retrain_every)):
        cutoff = dates[i]
        window_start = dates[i - train_days]
        window_end = dates[min(i + retrain_every, len(dates)) - 1]
        train_rows = frame[(column_of_date >= window_start) & (column_of_date < cutoff)]
        test_rows = frame[(column_of_date >= cutoff) & (column_of_date <= window_end)]
        if train_rows["symbol"].nunique() < min_names or test_rows.empty:
            continue
        model = lgb.LGBMRegressor(**LGB_PARAMS)
        model.fit(
            train_rows[feature_cols].to_numpy(dtype="float32"), train_rows["label"].to_numpy()
        )
        scored = test_rows[["date", "symbol", "label"]].copy()
        scored["pred"] = model.predict(test_rows[feature_cols].to_numpy(dtype="float32"))
        folds.append(scored)
    if not folds or model is None:
        raise ModelError(
            "no fold produced out-of-sample predictions — the panel is too thin for this setup"
        )
    preds = pd.concat(folds, ignore_index=True).rename(columns={"label": "fwd"})
    step = max(1, horizon)

    # The IC at other horizons, so the ranking can be asked "does the edge
    # survive being held longer?" instead of being taken at one number.
    close = D.features(D.instruments("all"), ["$close"], start, end)["$close"].unstack(level=0)
    ic_by_horizon = []
    for h in sorted({1, horizon, horizon * 2, horizon * 4}):
        scored = _with_forward(preds, _forward_returns(close, h))
        ic_by_horizon.append({"horizon": h, **ic_summary(rank_ic(scored, min_names))})

    buckets = bucket_frame(preds)
    sampled = buckets.iloc[::step]
    if sampled.empty:
        raise ModelError("no scored date carried enough names for a decile cross-section")
    long_short = sampled.iloc[:, -1] - sampled.iloc[:, 0]
    topk = top_k_frame(preds, top_k, step, benchmark)
    if predictions_csv is not None:
        write_predictions(preds, predictions_csv)
    result = _measure(
        preds, model, feature_cols, frame, dates, sampled, long_short, topk, ic_by_horizon,
        horizon=horizon, train_days=train_days, retrain_every=retrain_every,
        min_names=min_names, benchmark=benchmark, top_k=top_k, folds=len(folds),
    )
    result["predictions"] = {
        "csv": Path(predictions_csv).name if predictions_csv is not None else None,
        "rows": int(len(preds)),
        "dates": int(preds["date"].nunique()),
    }
    return result


def _measure(preds, model, feature_cols, frame, dates, sampled, long_short, topk, ic_by_horizon, *,
             horizon, train_days, retrain_every, min_names, benchmark, top_k, folds) -> dict:
    """Assemble the payload: IC, deciles, top-k, importances and provenance."""
    import lightgbm as lgb
    import qlib

    step = max(1, horizon)
    last_date = preds["date"].max()
    last = preds[preds["date"] == last_date].dropna(subset=["pred"])
    last = last.sort_values("pred", ascending=False)
    ranking = [
        {
            "symbol": str(row.symbol),
            "score": round(float(row.pred), 5),
            "percentile": round(100.0 * float(row.rank_pct), 1),
        }
        for row in last.assign(rank_pct=last["pred"].rank(pct=True)).itertuples()
    ]

    gains = np.asarray(model.feature_importances_, dtype=float)
    total_gain = float(gains.sum()) or 1.0
    importance = [
        {"name": name, "share": round(100.0 * float(gain) / total_gain, 1)}
        for name, gain in sorted(zip(feature_cols, gains), key=lambda kv: kv[1], reverse=True)[:10]
    ]
    has_topk = len(topk) > 0
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "disclaimer": DISCLAIMER,
        "provenance": {
            "qlib": getattr(qlib, "__version__", "unknown"),
            "lightgbm": lgb.__version__,
            "model": "Alpha158 + LGBMRegressor, walk-forward",
            "horizon_days": horizon,
            "train_days": train_days,
            "retrain_every": retrain_every,
            "folds": folds,
            "features": len(feature_cols),
            "symbols": int(frame["symbol"].nunique()),
            "rows": int(len(frame)),
            "sessions": int(len(dates)),
            "history_start": _day(dates[0]),
            "history_end": _day(dates[-1]),
            "oos_start": _day(dates[train_days]),
            "oos_end": _day(last_date),
            "oos_dates": int(preds["date"].nunique()),
        },
        "rank_ic": ic_summary(rank_ic(preds, min_names)),
        "ic_by_horizon": ic_by_horizon,
        "deciles": decile_table(sampled),
        "long_short": {
            "mean_period": round(float(long_short.mean()), 5),
            "sharpe": _round(annualised_sharpe(long_short, step), 2),
            "hit_rate": round(float((long_short > 0).mean()), 3),
            "periods": int(long_short.count()),
            "curve": curve(long_short),
        },
        "top_k": {
            "k": int(top_k),
            "mean_period": _round(float(topk["top_k"].mean()), 5) if has_topk else None,
            "universe_mean_period": _round(float(topk["universe"].mean()), 5) if has_topk else None,
            "sharpe": _round(annualised_sharpe(topk["top_k"], step), 2) if has_topk else None,
            "periods": int(len(topk)),
            "curve": curve(topk["top_k"]) if has_topk else [],
            "universe_curve": curve(topk["universe"]) if has_topk else [],
            "benchmark": benchmark,
            "benchmark_curve": curve(topk["benchmark"]) if has_topk else [],
        },
        "importance": importance,
        "ranking": ranking,
        "ranking_date": _day(last_date),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Train the research-only qlib model on a bar panel."
    )
    parser.add_argument(
        "--csv", required=True, help="long OHLCV panel: symbol,date,open,high,low,close,volume"
    )
    parser.add_argument("--out", required=True, help="directory for qlib_data/ and latest.json")
    parser.add_argument("--horizon", type=int, default=5)
    parser.add_argument("--train-days", type=int, default=252)
    parser.add_argument("--retrain-every", type=int, default=21)
    parser.add_argument("--min-names", type=int, default=8)
    parser.add_argument("--benchmark", default="SPY")
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        panel = pd.read_csv(args.csv)
        missing = {"symbol", "date", *FIELDS} - set(panel.columns)
        if missing:
            raise ModelError(f"panel CSV is missing columns: {sorted(missing)}")
        store = write_bin_store(panel, out / "qlib_data")
        result = train(
            Path(store["path"]),
            horizon=args.horizon,
            train_days=args.train_days,
            retrain_every=args.retrain_every,
            min_names=args.min_names,
            benchmark=args.benchmark,
            predictions_csv=out / "predictions.csv",
        )
    except ModelError as exc:
        # Leave any earlier latest.json in place: a failed refit must not be able
        # to erase the last result the dashboard could show.
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    result["store"] = {**store, "path": "qlib_data"}
    # Written through a temp file so a reader never sees half a JSON document.
    staging = out / "latest.json.tmp"
    staging.write_text(json.dumps(result))
    staging.replace(out / "latest.json")
    print(
        json.dumps(
            {
                "out": str(out),
                "symbols": store["symbols"],
                "rank_ic": result["rank_ic"]["mean"],
                "folds": result["provenance"]["folds"],
                "ranking_date": result["ranking_date"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
