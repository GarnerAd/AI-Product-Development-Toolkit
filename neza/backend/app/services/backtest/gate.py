"""The strategy backtest gate.

A candidate strategy only trades if it passes every check:
  - Deflated Sharpe: excess over the best-of-N luck bar (default > 1.0)
  - Deflated probability: the same statistic as a probability (default >= 95%),
    computed by `metrics.deflated_sharpe_of` so this gate and the BTST report
    cannot disagree about what "deflated" means
  - Max drawdown < 20%
  - Minimum trade count
  - Positive out-of-sample Sharpe (held-out tail)
  - Walk-forward: at least 50% of purged folds have positive OOS Sharpe
  - Real data: a candidate scored on the synthetic random walk is never
    approvable, however good its numbers look

Failures are returned as a list of reasons, never silently dropped.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ...config import get_settings
from . import strategies as strategy_registry
from .engine import BacktestConfig, BacktestEngine
from .metrics import deflated_sharpe_of
from .validation import cpcv


@dataclass
class GateResult:
    passed: bool
    sharpe: float
    deflated_sharpe: float  # excess over the luck bar — a ratio, may be negative
    dsr: float              # probability of clearing that bar — comparable to BTST
    max_drawdown: float
    trades: int
    oos_sharpe: float
    reasons: list[str] = field(default_factory=list)
    source: str = "real"    # where the price history came from


def _asset_class(spec: dict, symbol: str | None) -> str:
    """The screens to apply: the strategy's class, else the symbol's.

    "any" strategies (tsmom, etc.) follow the symbol being scored, so the same
    rule gets crypto tolerance on crypto pairs and the equity screens on
    equities. The crypto bars are deliberately looser (see config).
    """
    klass = (spec.get("asset_class") or "").strip().lower()
    if klass in ("equity", "crypto"):
        return klass
    return "crypto" if symbol and "/" in symbol else "equity"


class BacktestGate:
    def __init__(self, config: BacktestConfig | None = None) -> None:
        # An explicit config (tests) always wins over the per-symbol cost model.
        self._explicit_config = config is not None
        self.engine = BacktestEngine(config or BacktestConfig())

    def _engine_for(self, symbol: str | None) -> BacktestEngine:
        if self._explicit_config or not symbol:
            return self.engine
        return BacktestEngine(BacktestConfig.for_symbol(symbol))

    def _verdict(
        self,
        returns: np.ndarray,
        max_dd: float,
        trades: int,
        n_candidates: int,
        *,
        source: str = "real",
        asset_class: str = "equity",
    ) -> GateResult:
        settings = get_settings()
        risk_free = float(getattr(settings, "backtest_risk_free_rate", 0.0) or 0.0)
        crypto = asset_class == "crypto"
        min_excess = float(
            getattr(
                settings,
                "backtest_crypto_min_deflated_sharpe" if crypto else "backtest_min_deflated_sharpe",
                1.0,
            )
            or 0.0
        )
        min_dsr = float(
            getattr(settings, "backtest_crypto_min_dsr" if crypto else "backtest_min_dsr", 0.95)
            or 0.0
        )
        max_dd_floor = float(
            getattr(
                settings, "backtest_crypto_max_drawdown" if crypto else "backtest_max_drawdown", 0.20
            )
            or 0.0
        )
        min_oos = float(
            getattr(
                settings, "backtest_crypto_min_oos_sharpe" if crypto else "backtest_min_oos_sharpe", 0.0
            )
            or 0.0
        )
        wf_floor = float(
            getattr(settings, "backtest_crypto_min_wf_ratio" if crypto else "backtest_min_wf_ratio", 0.50)
            or 0.0
        )
        require_real = bool(getattr(settings, "backtest_require_real_data", True))

        stats = deflated_sharpe_of(returns, max(n_candidates, 1), risk_free)
        sharpe, excess, probability, bar = (
            stats["sharpe"],
            stats["excess"],
            stats["probability"],
            stats["bar"],
        )

        folds = cpcv(returns)
        oos_sharpe = float(np.mean(folds)) if folds else 0.0
        wf_ratio = float(np.mean([s > 0 for s in folds])) if folds else 0.0

        checks = [
            (excess > min_excess, f"deflated Sharpe {excess:.2f} ≤ {min_excess:g} (bar {bar:.2f})"),
            (probability >= min_dsr, f"deflated probability {probability:.1%} < {min_dsr:.0%}"),
            (max_dd > -max_dd_floor, f"max drawdown {max_dd:.1%} ≤ -{max_dd_floor:.0%}"),
            (trades >= 2, f"only {trades} trades (< 2)"),
            (oos_sharpe > min_oos, f"out-of-sample Sharpe {oos_sharpe:.2f} ≤ {min_oos:g}"),
            (wf_ratio >= wf_floor, f"walk-forward positive-folds {wf_ratio:.0%} < {wf_floor:.0%}"),
        ]
        # Synthetic history is listed last: it is a provenance failure, not a
        # performance one, and it must outrank every passing check.
        if require_real and source != "real":
            checks.append((False, f"history is {source}, not real bars — not approvable"))

        reasons = [msg for ok, msg in checks if not ok]
        return GateResult(
            passed=all(ok for ok, _ in checks),
            sharpe=round(sharpe, 3),
            deflated_sharpe=round(excess, 3),
            dsr=round(probability, 4),
            max_drawdown=round(max_dd, 4),
            trades=trades,
            oos_sharpe=round(oos_sharpe, 3),
            reasons=reasons,
            source=source,
        )

    def evaluate(
        self,
        strategy_id: str,
        params: dict,
        close: pd.Series,
        benchmark: pd.Series,
        n_candidates: int = 1,
        *,
        symbol: str | None = None,
        source: str = "real",
    ) -> GateResult:
        spec = strategy_registry.get_strategy(strategy_id)
        run = self._engine_for(symbol).run(close, spec["func"](close, params), benchmark)
        return self._verdict(
            run.returns.values,
            float(run.drawdown.min()),
            run.trades,
            n_candidates,
            source=source,
            asset_class=_asset_class(spec, symbol),
        )

    def evaluate_panel(
        self,
        strategy_id: str,
        params: dict,
        closes: dict[str, pd.Series],
        benchmark: pd.Series,
        n_candidates: int = 1,
        *,
        source: str = "real",
    ) -> GateResult:
        """Gate a multi-symbol strategy on its portfolio return series.

        The checks are identical to `evaluate` — only the way returns are
        produced differs — so a basket cannot slip through a softer bar.
        """
        spec = strategy_registry.get_strategy(strategy_id)
        panel_func = spec.get("panel_func")
        if panel_func is None:
            raise KeyError(f"{strategy_id} is not a panel strategy")
        sample = next(iter(closes))
        run = self._engine_for(sample).run_panel(closes, panel_func(closes, params), benchmark)
        return self._verdict(
            run.returns.values,
            float(run.drawdown.min()),
            run.trades,
            n_candidates,
            source=source,
            asset_class=_asset_class(spec, None),
        )

    def evaluate_class(
        self,
        strategy_id: str,
        params: dict,
        closes: dict[str, pd.Series],
        benchmark: pd.Series,
        n_candidates: int = 1,
        *,
        source: str = "real",
    ) -> GateResult:
        """Gate a single-name rule applied across its whole asset class.

        The rule runs on every symbol of the class and the daily returns are
        pooled into one cross-sectional mean — the diversified book the
        accepted parameterisation will actually be traded on. The weekly
        walk-forward scores this instead of one symbol's series, because a
        single name's held-out tail is a coin flip (tuning on AAPL alone never
        cleared the bar), while the class average is a stable read on the rule.
        The screens are the same `_verdict` as everywhere else.
        """
        spec = strategy_registry.get_strategy(strategy_id)
        if spec.get("panel_func") is not None:
            return self.evaluate_panel(
                strategy_id, params, closes, benchmark, n_candidates, source=source
            )
        engine = self._engine_for(next(iter(closes)))
        frames: dict[str, pd.Series] = {}
        trades = 0
        for symbol, close in closes.items():
            run = engine.run(close, spec["func"](close, params), benchmark)
            frames[symbol] = run.returns
            trades += run.trades
        pooled = pd.DataFrame(frames).mean(axis=1, skipna=True).dropna()
        equity = (1.0 + pooled).cumprod()
        max_dd = float((equity / equity.cummax() - 1.0).min())
        return self._verdict(
            pooled.values, max_dd, trades, n_candidates, source=source,
            asset_class=_asset_class(spec, None),
        )