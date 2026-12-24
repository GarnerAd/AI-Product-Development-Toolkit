#!/usr/bin/env python3
"""Gate every registered strategy against real daily bars, and rank the survivors.

This is the evidence a strategy needs before it can be wired into the strategy
agent: not "it backtests well", but "it clears the same gate the agent uses, on
real bars, across the universe it would trade". By default the database is not
touched; pass `--record` to file each verdict in the trial ledger
(`strategy_trials`) so the rejection reasons survive the run.

    cd neza/backend
    .venv/bin/python ../scripts/strategy_sweep.py            # all strategies
    .venv/bin/python ../scripts/strategy_sweep.py --json     # machine readable
    .venv/bin/python ../scripts/strategy_sweep.py --record   # also write the ledger

Read the result carefully: the gate charges one trial (n_candidates=1) so a
strategy here is judged on its own, not against a grid. A strategy that fails
every symbol is the expected outcome at ~10 bps round-trip on daily mega-caps.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db import get_session  # noqa: E402
from app.services import universe  # noqa: E402
from app.services.backtest import strategies as registry  # noqa: E402
from app.services.backtest import trials  # noqa: E402
from app.services.backtest.gate import BacktestGate  # noqa: E402
from app.services.backtest.service import BASKETS  # noqa: E402


def _symbols_for(asset_class: str) -> list[str]:
    if asset_class == "equity":
        return [s for s, _ in universe.UNIVERSE]
    if asset_class == "crypto":
        return [s for s, _ in universe.CRYPTO_UNIVERSE]
    return [s for s, _ in universe.TRADABLE]


def _basket_for(asset_class: str) -> str:
    return "CRYPTO" if asset_class == "crypto" else "UNIVERSE"


def _remember(session, strategy_id, params, result, *, scope, index) -> None:
    """File a verdict in the ledger, once per (params, scope, last bar).

    A sweep re-run on the same day sees the same bars, so without this guard
    every re-run would file a duplicate of every row.
    """
    if session is None:
        return
    if trials.seen(strategy_id, params, scope, trials.data_end(index), session=session) is not None:
        return
    trials.record(
        strategy_id, params, result, scope=scope, index=index, origin="sweep", session=session
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the raw result as JSON")
    parser.add_argument("--only", nargs="*", help="restrict to these strategy ids")
    parser.add_argument(
        "--record",
        action="store_true",
        help="append each verdict to the strategy trial ledger (off by default)",
    )
    args = parser.parse_args()

    gate = BacktestGate()
    benchmark = universe.benchmark_close()
    ledger = get_session() if args.record else None
    rows: list[dict] = []

    for strategy_id, spec in registry.STRATEGIES.items():
        if args.only and strategy_id not in args.only:
            continue
        params = dict(spec["default_params"])
        if spec.get("panel"):
            basket = _basket_for(spec.get("asset_class", "equity"))
            closes = {}
            for symbol in BASKETS[basket]:
                series = universe.real_close_series(symbol)
                if series is not None and len(series) >= 120:
                    closes[symbol] = series
            if len(closes) < 2:
                rows.append({"id": strategy_id, "panel": True, "tested": 0, "passed": 0,
                             "skipped": f"no real history for {basket}"})
                continue
            result = gate.evaluate_panel(strategy_id, params, closes, benchmark, 1, source="real")
            _remember(
                ledger,
                strategy_id,
                params,
                result,
                scope=f"basket:{basket}",
                index=max((c.index for c in closes.values()), key=len),
            )
            rows.append({
                "id": strategy_id, "panel": True, "basket": basket,
                "tested": len(closes), "passed": int(result.passed),
                "sharpe": result.sharpe, "deflated": result.deflated_sharpe, "dsr": result.dsr,
                "trades": result.trades,
                "reasons": result.reasons,
            })
            continue

        symbols = _symbols_for(spec.get("asset_class", "equity"))
        passes, sharpes, deficits, reasons = 0, [], [], Counter()
        tested = 0
        for symbol in symbols:
            close = universe.real_close_series(symbol)
            if close is None or len(close) < 120:
                continue
            tested += 1
            result = gate.evaluate(strategy_id, params, close, benchmark, 1,
                                   symbol=symbol, source="real")
            _remember(ledger, strategy_id, params, result, scope=symbol, index=close.index)
            sharpes.append(result.sharpe)
            deficits.append(result.deflated_sharpe)
            if result.passed:
                passes += 1
            for reason in result.reasons:
                # Strip the numbers so the histogram groups the same check.
                reasons[reason.split(" ")[0] + " " + reason.split(" ")[1]] += 1
        rows.append({
            "id": strategy_id, "panel": False, "tested": tested, "passed": passes,
            "sharpe": round(sum(sharpes) / len(sharpes), 3) if sharpes else None,
            "deflated": round(sum(deficits) / len(deficits), 3) if deficits else None,
            "reasons": [f"{k} ×{v}" for k, v in reasons.most_common(4)],
        })

    rows.sort(key=lambda r: (r["passed"], r.get("deflated") or -99), reverse=True)

    if ledger is not None:
        ledger.commit()
        ledger.close()

    if args.json:
        print(json.dumps(rows, indent=2))
        return 0

    print(f"{'strategy':22} {'class':7} {'pass':>9} {'avg Sharpe':>10} {'avg defl':>9}  top rejection")
    print("-" * 100)
    for row in rows:
        spec = registry.STRATEGIES[row["id"]]
        top = "; ".join(row.get("reasons", [])[:2]) if row.get("reasons") else "—"
        if row.get("skipped"):
            top = row["skipped"]
        print(
            f"{row['id']:22} {spec.get('asset_class', 'equity'):7} "
            f"{row['passed']:>4}/{row['tested']:<4} "
            f"{(row.get('sharpe') if row.get('sharpe') is not None else float('nan')):>10.2f} "
            f"{(row.get('deflated') if row.get('deflated') is not None else float('nan')):>9.2f}  {top}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
