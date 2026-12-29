#!/usr/bin/env python3
"""Does the qlib ranking add anything alongside the rules that already trade?

Stage 0 of the "earn a seat" question, and a measurement only: no API route, no
database, no `live` flag, nothing scheduled. Each row is a book — a rule's
target weights, or several rules composed by `portfolios` — run through the
same panel engine the Backtest tab uses, on the same bars, at the same cost.

    cd neza/backend
    .venv/bin/python ../scripts/qlib_alongside.py                 # the 39-name panel basis
    .venv/bin/python ../scripts/qlib_alongside.py --json
    .venv/bin/python ../scripts/qlib_alongside.py --source loop   # the 16-name nightly basis

Two bases are worth reporting because they disagree: the gate's evidence for
`qlib_rank` was measured on the qlib price panel (39 tradable names), while the
nightly review would see the smaller `BASKETS["UNIVERSE"]` basket.

Two compositions per pair, because the live path does the second:

* shared budget — `qlib + peer` at 25/50/75% of one normal position;
* additive — each rule keeps its own normal position, the way
  `Orchestrator._run_basket_leg` sizes every leg per rule.

Read the numbers with these approximations in mind:

* costs are the engine's flat default (5 + 2 bps), which is what the API's
  `/run` charges — not `BacktestConfig.for_symbol`'s per-venue costs the gate
  uses, and not the live risk layer's caps or one-order-per-tick competition;
* a single-name rule is lifted as "the names it wants, one name's size": its
  own magnitude and its short side are dropped, matching what reaches
  execution, and each name is `1 / slots` of the book with `slots` that rule's
  median breadth (`portfolios.sleeve`) — so a rule with wide breadth holds a
  wider book rather than a thinner one;
* in an additive row, a name two rules both want is clipped to a weight of 1
  by `run_panel`, so the measurement understates how much the live path would
  accumulate in a shared name (it would hold two positions);
* the window starts at the first bar a score can be acted on, so the flat
  stretch before the walk-forward scores begin cannot dilute the comparison —
  every row is measured on identical bars.

The database is not touched: pass nothing, and nothing is written.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import get_settings  # noqa: E402
from app.services.backtest import metrics as bt_metrics  # noqa: E402
from app.services.backtest import portfolios  # noqa: E402
from app.services.backtest import strategies as registry  # noqa: E402
from app.services.backtest.engine import BacktestEngine  # noqa: E402
from app.services.qlib_model import service as qlib  # noqa: E402

SINGLE_NAME = (
    "momentum_n",
    "mean_reversion",
    "breakout",
    "tsmom_vol_target",
    "rsi2_trend_reversal",
)
PANEL_PEERS = ("xsec_momentum", "pairs_statarb")
BENCHMARK = "SPY"

# The API's metric names, in the order the table prints them.
_COLUMNS = (
    "cagr",
    "sharpe",
    "excess",
    "deflated_sharpe",
    "max_drawdown",
    "alpha",
    "beta",
    "volatility",
    "trades",
    "gross",
)


# --- the two bases -----------------------------------------------------------


def _panel_basis() -> tuple[dict[str, pd.Series], pd.Series]:
    """The qlib price panel: every name the walk-forward was scored on."""
    path = qlib.cache_dir() / "panel.csv"
    frame = pd.read_csv(path, parse_dates=["date"])
    wide = frame.pivot(index="date", columns="symbol", values="close").sort_index()
    closes = {name: wide[name].dropna() for name in wide.columns if name != BENCHMARK}
    return closes, wide[BENCHMARK].dropna()


def _loop_basis() -> tuple[dict[str, pd.Series], pd.Series]:
    """What the nightly review sees: the universe basket and its benchmark."""
    from app.services import universe
    from app.services.backtest.service import BASKETS

    closes: dict[str, pd.Series] = {}
    for symbol in BASKETS["UNIVERSE"]:
        series = universe.real_close_series(symbol)
        if series is not None and len(series.dropna()) > 1:
            closes[symbol] = series.astype(float).dropna()
    benchmark = universe.real_close_series(BENCHMARK)
    if benchmark is None:
        raise SystemExit("no SPY bars: the loop basis needs a benchmark")
    return closes, benchmark.astype(float).dropna()


# --- books -------------------------------------------------------------------


def _sleeves(closes: dict[str, pd.Series], params: dict) -> dict[str, pd.DataFrame]:
    """Every rule that trades or is waiting for a seat, as a panel book."""
    books: dict[str, pd.DataFrame] = {}
    books["qlib_rank"] = registry.qlib_rank(closes, params)
    for strategy_id in PANEL_PEERS:
        spec = registry.STRATEGIES[strategy_id]
        books[strategy_id] = spec["panel_func"](closes, dict(spec["default_params"]))
    for strategy_id in SINGLE_NAME:
        spec = registry.STRATEGIES[strategy_id]
        books[strategy_id] = portfolios.sleeve(spec["func"], closes, dict(spec["default_params"]))
    return books


# --- measurement -------------------------------------------------------------


def _measure(
    engine: BacktestEngine,
    closes: dict[str, pd.Series],
    book: pd.DataFrame,
    benchmark: pd.Series,
    start: pd.Timestamp,
    risk_free: float,
    n_trials: int,
) -> dict:
    """One book, one window: the metrics `_run_panel_backtest` reports.

    The engine runs over the whole frame — the book was computed on the whole
    series, so every sleeve is warm — and the window is then cut out of its
    output: equity is rebuilt from the window's first day, which is what
    "start this book when the model first has an opinion" means.
    """
    run = engine.run_panel(closes, book, benchmark)

    returns = run.returns.loc[start:]
    equity = engine.config.initial_capital * (1.0 + returns).cumprod()
    bench_returns = run.benchmark.pct_change().fillna(0.0).loc[start:]
    bench_equity = engine.config.initial_capital * (1.0 + bench_returns).cumprod()

    # One leg changing size on one day — the engine's own definition of a trade.
    held = book.reindex(run.dates).ffill().fillna(0.0).clip(-1.0, 1.0).shift(1).fillna(0.0)
    delta = (held - held.shift(1).fillna(0.0)).abs().loc[start:]
    trades = int((delta > 1e-9).sum().sum())

    in_market = run.positions.loc[start:] != 0
    win_rate = float((returns[in_market] > 0.0).mean()) if in_market.any() else 0.0

    out = bt_metrics.compute_metrics(
        returns.to_numpy(),
        bench_returns.to_numpy(),
        equity.to_numpy(),
        bench_equity.to_numpy(),
        engine.config.initial_capital,
        trades,
        win_rate,
        n_trials,
        risk_free,
    )
    out["gross"] = float(portfolios.gross(book.loc[start:]).mean())
    out["in_market"] = float(in_market.mean())
    out["returns"] = returns

    # What the gate actually screens on: the Sharpe in excess of the best-of-N
    # luck bar, and that same test as a probability (`deflated_sharpe` above is
    # the probability; the screen that binds at the default settings is the
    # excess against `backtest_min_deflated_sharpe`).
    deflation = bt_metrics.deflated_sharpe_of(returns.to_numpy(), n_trials, risk_free)
    out["bar"] = deflation["bar"]
    out["excess"] = deflation["excess"]
    settings = get_settings()
    out["clears_gate"] = bool(
        out["excess"] >= settings.backtest_min_deflated_sharpe
        and out["deflated_sharpe"] >= settings.backtest_min_dsr
    )
    return out


# --- the report --------------------------------------------------------------


def _row(label: str, stats: dict, base: dict | None) -> dict:
    row = {"label": label, **{key: stats.get(key) for key in _COLUMNS}}
    row["clears_gate"] = bool(stats.get("clears_gate"))
    if base is not None:
        row["delta_sharpe"] = row["sharpe"] - base["sharpe"]
        row["delta_max_drawdown"] = row["max_drawdown"] - base["max_drawdown"]
    return row


def _fmt(row: dict) -> str:
    def pct(key: str) -> str:
        value = row.get(key)
        return f"{value * 100:6.1f}%" if value is not None else "     —"

    delta = ""
    if row.get("delta_sharpe") is not None:
        delta = (
            f"   Δ Sharpe {row['delta_sharpe']:+.2f}"
            f"   Δ maxDD {row['delta_max_drawdown'] * 100:+.1f}%"
        )
    clears = "*" if row.get("clears_gate") else " "
    return (
        f"{row['label']:34} {pct('cagr')} {row['sharpe']:7.2f} {row['excess']:+7.2f} "
        f"{row['deflated_sharpe']:5.2f}{clears} {pct('max_drawdown')} "
        f"{pct('alpha')} {row['beta']:6.2f} {pct('volatility')} {row['trades']:>7} "
        f"{row['gross']:6.2f}{delta}"
    )


def _header() -> str:
    return (
        f"{'book':34} {'CAGR':>7} {'Sharpe':>7} {'excess':>7} {'DSR':>6} {'maxDD':>7} "
        f"{'alpha':>7} {'beta':>6} {'vol':>7} {'trades':>7} {'gross':>6}"
    )


# --- the walk ----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=("panel", "loop"), default="panel")
    parser.add_argument("--top-k", type=int, default=None, help="override qlib_rank top_k")
    parser.add_argument("--rebalance-days", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    closes, benchmark = _panel_basis() if args.source == "panel" else _loop_basis()

    try:
        scores = qlib.predictions()
    except qlib.NoPredictions as exc:
        print(f"no scores to measure: {exc}", file=sys.stderr)
        return 2

    params = dict(registry.STRATEGIES["qlib_rank"]["default_params"])
    if args.top_k is not None:
        params["top_k"] = args.top_k
    if args.rebalance_days is not None:
        params["rebalance_days"] = args.rebalance_days

    books = _sleeves(closes, params)

    # The first bar a score can be acted on: the session after the first score.
    sessions = sorted(set().union(*(set(close.index) for close in closes.values())))
    scored = scores.index.intersection(pd.DatetimeIndex(sessions))
    after = [day for day in sessions if scored.size and day > scored[0]]
    if not after:
        print("no session after the first score: nothing to measure", file=sys.stderr)
        return 2
    start = pd.Timestamp(after[0])

    engine = BacktestEngine()
    risk_free = float(get_settings().backtest_risk_free_rate)

    def stats(book: pd.DataFrame) -> dict:
        return _measure(engine, closes, book, benchmark, start, risk_free, trials)

    def split(names: tuple[str, ...]) -> pd.DataFrame:
        """One normal position divided equally between the rules in the book."""
        return portfolios.blend([books[name] for name in names], [1.0 / len(names)] * len(names))

    # Every composition below is a look, so the deflated Sharpe is charged for
    # all of them the way the gate charges for a grid.
    trials = len(books) + 3 * len(PANEL_PEERS) + 3 * len(SINGLE_NAME) + 4

    alone = {name: stats(books[name]) for name in books}
    rows: list[dict] = [_row(name, alone[name], None) for name in books]

    for peer in (*PANEL_PEERS, *SINGLE_NAME):
        for weight in (0.25, 0.5, 0.75):
            blended = portfolios.blend([books["qlib_rank"], books[peer]], [weight, 1.0 - weight])
            label = f"qlib {int(weight * 100)}% + {peer}"
            rows.append(_row(label, stats(blended), alone[peer]))
        added = portfolios.add(books["qlib_rank"], books[peer])
        rows.append(_row(f"qlib + {peer} (additive)", stats(added), alone[peer]))

    composites = [
        _row(label, stats(split(names)), None)
        for label, names in (
            ("single-name rules", SINGLE_NAME),
            ("single-name + qlib", ("qlib_rank", *SINGLE_NAME)),
            ("all rules, no qlib", (*PANEL_PEERS, *SINGLE_NAME)),
            ("all rules + qlib", ("qlib_rank", *PANEL_PEERS, *SINGLE_NAME)),
        )
    ]
    base = composites[0]
    for row in composites[1:]:
        row["delta_sharpe"] = row["sharpe"] - base["sharpe"]
        row["delta_max_drawdown"] = row["max_drawdown"] - base["max_drawdown"]

    window = next(iter(books.values())).loc[start:]
    header = {
        "source": args.source,
        "names": len(closes),
        "sessions": int(window.shape[0]),
        "start": str(start.date()),
        "end": str(window.index[-1].date()),
        "qlib_params": params,
        "cost_bps": engine.config.slippage_bps + engine.config.commission_bps,
        "n_trials": trials,
        "luck_bar": float(alone["qlib_rank"]["bar"]),
        "correlation": float(alone["qlib_rank"]["returns"].corr(alone["xsec_momentum"]["returns"])),
    }

    if args.json:
        payload = {
            "header": header,
            "alone": rows[: len(books)],
            "pairs": rows[len(books) :],
            "composites": composites,
        }
        print(json.dumps(payload, indent=2, default=float))
        return 0

    print(
        f"basis: {args.source}  ·  {header['names']} names  ·  {header['sessions']} sessions "
        f"{header['start']} → {header['end']}  ·  {header['cost_bps']:.0f} bps per unit traded"
    )
    print(f"qlib_rank params: {params}  ·  deflated Sharpe charged for {trials} trials")
    settings = get_settings()
    print(
        f"daily return correlation, qlib_rank vs xsec_momentum: {header['correlation']:.3f}"
        f"  ·  luck bar for {trials} trials: {header['luck_bar']:.3f}"
    )
    print(
        f"excess is Sharpe over that bar; * marks both of the gate's deflated screens "
        f"(excess >= {settings.backtest_min_deflated_sharpe:.2f} and "
        f"DSR >= {settings.backtest_min_dsr:.2f})\n"
    )

    print("each rule on its own")
    print(_header())
    for row in rows[: len(books)]:
        print(_fmt(row))

    print("\nalongside a peer  (Δ against that peer alone; Δ maxDD positive is shallower)")
    print(_header())
    for row in rows[len(books) :]:
        print(_fmt(row))

    print("\ncomposites  (one position split equally between the rules)")
    print(_header())
    for row in composites:
        print(_fmt(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
