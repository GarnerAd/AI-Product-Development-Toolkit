"""VaR and stress computed on the live broker book.

Three honest limits, stated here rather than implied by a tidy table:

* Observations are whatever history the market provides for the held symbols,
  aligned on common dates — not a designed sample.
* The crisis scenarios were written for a multi-asset fund holding SPY/QQQ/TLT
  and friends. A holding the scenario names gets that shock directly; anything
  else takes the scenario's equity shock through its own beta to SPY, blended
  halfway to the market because correlations rise in a crash. It is still an
  approximation, and the payload says so.
* A linear book has no options, so greeks are `None` rather than zeroes.

Kept separate from `service.overview()` so the demo book keeps its own,
better-conditioned numbers.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from ..market_data.bars import bar_symbol as _bar_symbol, daily_closes
from . import coverage
from . import stress as stress_mod
from .var import kupiec, portfolio_returns, var_methods

logger = logging.getLogger(__name__)

BENCHMARK = "SPY"
# Below this the quantile estimates are noise; report that instead of a number.
MIN_OBSERVATIONS = 40
# Calm-period daily betas understate how holdings move in a crash: correlations
# rise and defensives stop defending. For stress only, a beta is blended
# halfway toward the market and clamped, so JNJ's near-zero sample beta still
# takes a crash hit and AMD's 2.5 does not double the market's fall.
CRISIS_WEIGHT = 0.5
MIN_CRISIS_BETA = 0.25
MAX_CRISIS_BETA = 3.0


def bar_symbol(symbol: str, asset_class: str | None = None) -> str:
    """Deprecated shim: the mapping now lives in `bars.bar_symbol`."""
    return _bar_symbol(symbol, asset_class)


def _betas(returns: pd.DataFrame) -> dict[str, float | None]:
    """Beta of each holding to SPY, from the same return sample."""
    if BENCHMARK not in returns.columns:
        return {column: None for column in returns.columns}
    bench_var = float(returns[BENCHMARK].var(ddof=1))
    out: dict[str, float | None] = {}
    for column in returns.columns:
        if column == BENCHMARK:
            continue
        out[column] = (
            round(float(returns[column].cov(returns[BENCHMARK])) / bench_var, 3)
            if bench_var > 0
            else None
        )
    return out


def _crisis_beta(beta: float | None) -> float:
    """Beta to apply to a crisis shock: half the estimate, half the market."""
    if beta is None:
        return 1.0
    blended = CRISIS_WEIGHT * beta + (1.0 - CRISIS_WEIGHT)
    return max(MIN_CRISIS_BETA, min(MAX_CRISIS_BETA, blended))


def crisis_betas(betas: dict[str, float | None]) -> dict[str, float]:
    """The betas actually used by the stress rows, for the payload to expose."""
    return {symbol: round(_crisis_beta(beta), 3) for symbol, beta in betas.items()}


def _risk_contributions(portfolio: pd.DataFrame, weights: np.ndarray) -> list[dict]:
    """Each holding's share of portfolio variance, and the inverse-vol alternative.

    Euler decomposition: share_i = w_i * (Σw)_i / (w'Σw), summing to 1 across
    holdings (cash has no variance so it is not a row). Shown beside the plain
    weight so a position that is 10% of the book but 40% of the risk is visible.
    The inverse-vol column is the weight 1/vol would give instead — a sizing
    reference, not a recommendation, and it ignores correlations entirely.
    """
    cov = portfolio.cov().values
    portfolio_var = float(weights @ cov @ weights)
    vols = portfolio.std(ddof=1).values * np.sqrt(252)
    safe = np.where(vols > 0, vols, np.inf)
    inv = 1.0 / safe
    inv_weights = inv / inv.sum() if float(inv.sum()) > 0 else np.zeros_like(inv)
    marginals = cov @ weights
    out: list[dict] = []
    for i, symbol in enumerate(portfolio.columns):
        share = float(weights[i] * marginals[i] / portfolio_var) if portfolio_var > 0 else None
        out.append(
            {
                "symbol": symbol,
                "weight": round(float(weights[i]), 4),
                "risk_share": round(share, 4) if share is not None else None,
                "ann_vol": round(float(vols[i]), 4),
                "inverse_vol_weight": round(float(inv_weights[i]), 4),
                "overweight": (
                    round(float(weights[i] - inv_weights[i]), 4) if inv.sum() > 0 else None
                ),
            }
        )
    return out


def _stress(positions: list[tuple[str, float]], betas: dict[str, float | None]) -> list[dict]:
    """Apply each scenario's shocks: directly where the table names the
    holding, otherwise the scenario's equity shock through its crisis beta."""
    out: list[dict] = []
    for name, description, shocks in stress_mod.SCENARIOS:
        equity_shock = float(shocks.get(BENCHMARK, 0.0))
        pnl = 0.0
        applied: set[str] = set()
        for symbol, market_value in positions:
            own = shocks.get(symbol)
            if own is not None:
                pnl += market_value * own
                applied.add("direct")
            else:
                pnl += market_value * _crisis_beta(betas.get(symbol)) * equity_shock
                applied.add("beta")
        out.append(
            {
                "name": name,
                "description": description,
                "pnl": round(pnl, 2),
                "basis": "direct" if applied == {"direct"} else "beta" if applied == {"beta"} else "mixed",
            }
        )
    return out


def _empty(nav: float, note: str, **extra) -> dict:
    return {
        "source": "broker",
        "nav": round(nav, 2),
        "var": None,
        "greeks": None,
        "betas": {},
        "stress": [],
        "risk_contribution": [],
        "observations": 0,
        "note": note,
        "excluded": [],
        **extra,
    }


def live_risk() -> dict:
    """VaR, Kupiec calibration and crisis stress for the real book."""
    from .. import broker_book
    from ...brokers.base import BrokerUnavailable

    try:
        book = broker_book.snapshot()
    except BrokerUnavailable:
        # The screen falls back to the demo payload it already has.
        return {"source": "demo", "note": "broker unavailable — showing the demo book",
                "risk_contribution": []}

    account = book["account"]
    nav = account.equity or 0.0
    # `owned`: risk is a property of what the account holds, and a position with
    # a working exit still carries its risk until the fill.
    positions = book["owned"]

    if not positions or nav <= 0:
        return _empty(nav, "No open positions — there is nothing to measure yet.")

    pairs = [(bar_symbol(p.symbol, p.asset_class), p) for p in positions]
    closes = daily_closes([symbol for symbol, _ in pairs] + [BENCHMARK])
    usable = [
        (symbol, position)
        for symbol, position in pairs
        if symbol in closes and len(closes[symbol]) >= MIN_OBSERVATIONS
    ]
    # An option contract three weeks from listing has a couple of dozen bars:
    # too few for a VaR sample, but it still carries weight in the book. Name it
    # in the note with that weight instead of letting it disappear.
    left_out = coverage.excluded(
        [(symbol, position.market_value) for symbol, position in pairs],
        closes,
        nav,
        MIN_OBSERVATIONS,
    )
    if not usable:
        note = "No usable price history for the held symbols."
        detail = coverage.excluded_note(left_out)
        return _empty(nav, f"{note} {detail}".strip(), excluded=left_out)

    frame = pd.DataFrame({symbol: closes[symbol] for symbol, _ in usable})
    if BENCHMARK in closes:
        frame[BENCHMARK] = closes[BENCHMARK]
    # dropna on the union index keeps only dates every series shares, so crypto
    # is sampled on the equity calendar alongside the rest.
    returns = frame.dropna().pct_change().dropna()
    observations = len(returns)
    if observations < MIN_OBSERVATIONS:
        detail = coverage.excluded_note(left_out)
        return _empty(
            nav,
            f"Only {observations} aligned observations — too few for a stable estimate. {detail}".strip(),
            observations=observations,
            excluded=left_out,
        )

    symbols = [symbol for symbol, _ in usable]
    weights = np.array([position.market_value / nav for _, position in usable])

    portfolio = returns[symbols]
    methods = var_methods(portfolio, weights=weights, nav=nav)
    calibration = kupiec(portfolio_returns(portfolio, weights))
    betas = _betas(returns)

    stress_rows = _stress(
        [(symbol, position.market_value) for symbol, position in usable], betas
    )
    for row in stress_rows:
        row["pnl_pct"] = round(row["pnl"] / nav, 4)

    return {
        "source": "broker",
        "nav": round(nav, 2),
        "var": {"nav": round(nav, 2), "methods": methods, "kupiec": calibration},
        "greeks": None,
        "betas": betas,
        "crisis_betas": crisis_betas(betas),
        "stress": stress_rows,
        "risk_contribution": _risk_contributions(portfolio, weights),
        "observations": observations,
        "excluded": left_out,
        "note": (
            f"Estimated from {observations} days of real closes that all {len(symbols)} "
            "symbols held share with SPY. Crash losses take the market's equity shock "
            "and scale it by each holding's crisis beta; the bonds, gold and oil these "
            "scenarios also shock are not held, so those legs do nothing here."
            + (f" {coverage.excluded_note(left_out)}" if left_out else "")
        ),
        "method": (
            f"VaR, betas and the Kupiec test use the {observations} sessions on which "
            "every held symbol and SPY all closed; crypto is sampled on those equity "
            "days only. A crisis beta is half the calm-period beta to SPY plus half the "
            f"market, clamped to {MIN_CRISIS_BETA}–{MAX_CRISIS_BETA}, because correlations "
            "rise in a crash. The betas are linear and were measured in a quiet sample, "
            "so the tail is probably understated."
        ),
    }
