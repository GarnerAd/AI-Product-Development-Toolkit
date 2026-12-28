"""Strategy registry.

Each strategy is a pure function `(close: Series, params: dict) -> Series` that
returns a target weight in [-1, 1] computed from information available at time t
(so `close[t]` may be used, but nothing beyond it). The engine shifts signals a
bar to avoid lookahead. Each entry also declares a parameter grid for the
Optimize sweep.
"""
from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

# Same-sector pairs within the tradable universe: high correlation and a
# plausible common factor, which is what makes a spread trade a spread trade
# rather than two unrelated bets.
PAIRS: list[tuple[str, str]] = [
    ("KO", "PG"),
    ("XOM", "CVX"),
    ("JPM", "BAC"),
    ("MSFT", "GOOGL"),
    ("BTC/USD", "ETH/USD"),
]


def momentum_12_1(close: pd.Series, params: dict) -> pd.Series:
    """Classic 12-1 momentum: 12m lookback, skipping the most recent month."""
    skip = int(params.get("skip", 21))
    lookback = int(params.get("lookback", 252))
    mom = close.shift(skip) / close.shift(lookback) - 1.0
    return (mom > 0).astype(float).fillna(0.0)


def momentum_n(close: pd.Series, params: dict) -> pd.Series:
    """Long when price is above its N-day prior level."""
    lookback = int(params.get("lookback", 90))
    mom = close / close.shift(lookback) - 1.0
    return (mom > 0).astype(float).fillna(0.0)


def mean_reversion(close: pd.Series, params: dict) -> pd.Series:
    """Short when a z-score is high, long when low (vs rolling mean)."""
    window = int(params.get("window", 20))
    entry = float(params.get("entry", 1.5))
    roll = close.rolling(window).mean()
    std = close.rolling(window).std().replace(0.0, float("nan"))
    z = (close - roll) / std
    sig = pd.Series(0.0, index=close.index)
    sig[z > entry] = -1.0
    sig[z < -entry] = 1.0
    return sig.fillna(0.0)


def breakout(close: pd.Series, params: dict) -> pd.Series:
    """Donchian channel: long above N-day high, short below N-day low."""
    lookback = int(params.get("lookback", 55))
    upper = close.rolling(lookback).max().shift(1)
    lower = close.rolling(lookback).min().shift(1)
    sig = pd.Series(0.0, index=close.index)
    sig[close > upper] = 1.0
    sig[close < lower] = -1.0
    return sig.fillna(0.0)


def buy_hold(close: pd.Series, params: dict) -> pd.Series:
    """Always long — the baseline reference."""
    return pd.Series(1.0, index=close.index)


def tsmom_vol_target(close: pd.Series, params: dict) -> pd.Series:
    """Time-series momentum with volatility targeting (managed-futures staple).

    Direction is the average sign of the 21/63/126-day returns; size is
    `target_vol / realised_vol`, so the bet shrinks in turbulent markets and
    grows in calm ones instead of being a constant notional. Long-only by
    default because the execution path buys rather than shorts.
    """
    lookbacks = params.get("lookbacks", (21, 63, 126))
    target_vol = float(params.get("target_vol", 0.15))
    vol_window = int(params.get("vol_window", 63))
    long_only = bool(params.get("long_only", True))

    signs = [np.sign(close / close.shift(int(lb)) - 1.0) for lb in lookbacks]
    direction = sum(signs) / len(signs)
    realised = close.pct_change().rolling(vol_window).std() * np.sqrt(252.0)
    scale = (target_vol / realised.replace(0.0, np.nan)).clip(upper=1.0)
    sig = (direction * scale).clip(-1.0, 1.0).fillna(0.0)
    if long_only:
        sig = sig.clip(lower=0.0)
    return sig


def rsi2_trend_reversal(close: pd.Series, params: dict) -> pd.Series:
    """Short-horizon reversal inside an uptrend (Lehmann 1990; Jegadeesh 1990).

    Buy when 2-period RSI is washed out (below `rsi_entry`) while price is above
    its long moving average; exit when RSI recovers (above `rsi_exit`) or after
    `max_hold` bars. The trend filter is what separates this from catching a
    falling knife: reversal works in uptrends, not on broken names.
    """
    entry = float(params.get("rsi_entry", 10.0))
    exit_level = float(params.get("rsi_exit", 60.0))
    trend_ma = int(params.get("trend_ma", 200))
    max_hold = int(params.get("max_hold", 5))

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=0.5, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=0.5, adjust=False).mean()
    rsi = (100.0 * gain / (gain + loss).replace(0.0, np.nan)).fillna(50.0)
    above_trend = (close > close.rolling(trend_ma).mean()).fillna(False).to_numpy()
    rsi_values = rsi.to_numpy()

    out = np.zeros(len(close))
    holding = False
    held_days = 0
    for i in range(len(close)):
        if not holding:
            if above_trend[i] and rsi_values[i] < entry:
                holding = True
                held_days = 0
        else:
            held_days += 1
            if rsi_values[i] > exit_level or held_days >= max_hold:
                holding = False
        out[i] = 1.0 if holding else 0.0
    return pd.Series(out, index=close.index)


def xsec_momentum(closes: dict[str, pd.Series], params: dict) -> pd.DataFrame:
    """Cross-sectional relative strength: hold the strongest names, equal weight.

    Every `rebalance_days` bars the universe is ranked by trailing return and
    the top `top_k` with a positive absolute return are bought. The absolute
    filter is the "dual momentum" rule: being the best of a falling market is
    not a reason to be long.
    """
    lookback = int(params.get("lookback", 63))
    rebalance = int(params.get("rebalance_days", 5))
    top_k = int(params.get("top_k", 3))

    frame = pd.DataFrame({s: pd.Series(c, dtype=float) for s, c in closes.items()}).sort_index()
    momentum = frame / frame.shift(lookback) - 1.0
    # Only rebalance bars state a book; every other bar is NaN so the forward
    # fill carries the position between rebalances. A dense frame of zeros would
    # read as "go flat the day after every rebalance" — the book would be held
    # for one day in five and the test would measure noise, not momentum.
    targets = pd.DataFrame(np.nan, index=frame.index, columns=frame.columns)
    for i in range(lookback, len(frame), rebalance):
        row = momentum.iloc[i].dropna()
        winners = row[row > 0.0].nlargest(top_k)
        targets.iloc[i] = 0.0  # a rebalance replaces the whole book, cash included
        if winners.empty:
            continue  # all down: stay in cash
        targets.loc[frame.index[i], winners.index] = 1.0 / top_k
    return targets.ffill().fillna(0.0)


def pairs_statarb(closes: dict[str, pd.Series], params: dict) -> pd.DataFrame:
    """Pairs trade on the log-price spread of same-sector names.

    Enter when the z-score of a pair's spread is stretched beyond `entry` and
    exit when it reverts inside `exit`. The long-only default buys the cheap
    leg (the rich leg is not shortable in the current execution path); with
    `allow_short` both legs are traded and the book is market-neutral.
    """
    pairs = params.get("pairs") or PAIRS
    window = int(params.get("window", 60))
    entry = float(params.get("entry", 2.0))
    exit_z = float(params.get("exit", 0.5))
    allow_short = bool(params.get("allow_short", False))
    leg_weight = float(params.get("leg_weight", 0.5))

    frame = pd.DataFrame({s: pd.Series(c, dtype=float) for s, c in closes.items()}).sort_index()
    targets = pd.DataFrame(0.0, index=frame.index, columns=frame.columns)
    for a, b in pairs:
        if a not in frame.columns or b not in frame.columns:
            continue
        pair = frame[[a, b]].dropna()
        if len(pair) < window * 2:
            continue
        spread = np.log(pair[a]) - np.log(pair[b])
        mean = spread.rolling(window).mean()
        std = spread.rolling(window).std()
        z = (spread - mean) / std.replace(0.0, np.nan)
        state = 0  # 1 = a is cheap, -1 = a is rich
        for i in range(window, len(pair)):
            zi = z.iloc[i]
            if np.isnan(zi):
                continue
            if state == 0:
                if zi <= -entry:
                    state = 1
                elif zi >= entry:
                    state = -1
            elif abs(zi) < exit_z:
                state = 0
            row = pair.index[i]
            targets.loc[row, a] = 0.0
            targets.loc[row, b] = 0.0
            if state == 1:
                targets.loc[row, a] = leg_weight
                if allow_short:
                    targets.loc[row, b] = -leg_weight
            elif state == -1:
                if allow_short:
                    targets.loc[row, a] = -leg_weight
                    targets.loc[row, b] = leg_weight
                else:
                    # Long-only: the cheap leg of a rich spread is b.
                    targets.loc[row, b] = leg_weight
    return targets


def qlib_rank(closes: dict[str, pd.Series], params: dict) -> pd.DataFrame:
    """Hold the qlib model's highest-scoring names, equal weight.

    Research only, and the only strategy here that reads something other than
    prices: the model's walk-forward scores (`qlib_model.service.predictions`),
    where a session's score came from a fit that never saw that session. Two
    conventions keep the book honest against the label the model was trained on:

    * The label measures the return from the *next* close, so the score from
      session t is acted on at t+1's close — one session later, never same-bar.
    * A name is only bought when the score is positive (`min_score`): a model
      that expects a fall is not a reason to be long, which is the same rule
      `xsec_momentum` applies to absolute momentum.

    Sessions before the first out-of-sample fold have no score, so the book
    stays in cash there; between rebalances the previous targets carry forward.
    """
    from ..qlib_model import service as qlib_model

    rebalance = max(1, int(params.get("rebalance_days", 5)))
    top_k = max(1, int(params.get("top_k", 5)))
    min_score = float(params.get("min_score", 0.0))

    scores = qlib_model.predictions()
    frame = pd.DataFrame({s: pd.Series(c, dtype=float) for s, c in closes.items()}).sort_index()
    # One session's lag: the score dated t is acted on at t+1's close, which is
    # where the model's label starts measuring from.
    scored = scores.reindex(index=frame.index, columns=frame.columns).shift(1)
    targets = pd.DataFrame(np.nan, index=frame.index, columns=frame.columns)
    for i in range(0, len(frame), rebalance):
        raw = scored.iloc[i].dropna()
        if raw.empty:
            continue  # no score yet for this session: still in cash, nothing to say
        targets.iloc[i] = 0.0  # a rebalance replaces the whole book, cash included
        winners = raw[raw > min_score].nlargest(top_k)
        if winners.empty:
            continue  # every score below the floor: sit the period out
        targets.loc[frame.index[i], winners.index] = 1.0 / len(winners)
    return targets.ffill().fillna(0.0)


# `asset_class` scopes the nightly review (an equity rule is not scored on a
# crypto series it was never meant for); `live` marks the families the strategy
# agent may actually propose — references and baselines are BTST-only.
STRATEGIES: dict[str, dict] = {
    "momentum_12_1": {
        "name": "Momentum 12-1",
        "description": "Long when 12-month momentum (skipping the last month) is positive.",
        "func": momentum_12_1,
        "default_params": {"skip": 21, "lookback": 252},
        "grid": {"skip": [21], "lookback": [126, 252, 504]},
        "asset_class": "equity",
        "live": False,
        "symbol": "KO",
    },
    "momentum_n": {
        "name": "Momentum (lookback)",
        "description": "Long when price is above its N-day prior level.",
        "func": momentum_n,
        "default_params": {"lookback": 90},
        "grid": {"lookback": [21, 63, 126, 252]},
        "asset_class": "equity",
        "live": True,
    },
    "mean_reversion": {
        "name": "Mean Reversion (z-score)",
        "description": "Short z>entry, long z<-entry vs a rolling mean.",
        "func": mean_reversion,
        "default_params": {"window": 20, "entry": 1.5},
        "grid": {"window": [10, 20, 40], "entry": [1.0, 1.5, 2.0]},
        "asset_class": "equity",
        "live": True,
    },
    "breakout": {
        "name": "Donchian Breakout",
        "description": "Long above the N-day high, short below the N-day low.",
        "func": breakout,
        "default_params": {"lookback": 55},
        "grid": {"lookback": [20, 55, 120]},
        "asset_class": "crypto",
        "live": True,
        "symbol": "BTC/USD",
    },
    "buy_hold": {
        "name": "Buy & Hold",
        "description": "Always long — the benchmark reference.",
        "func": buy_hold,
        "default_params": {},
        "grid": {},
        "asset_class": "any",
        "live": False,
    },
    "tsmom_vol_target": {
        "name": "TSMOM Vol-Target",
        "description": "Long when 21/63/126-day momentum is positive, sized to a vol target.",
        "func": tsmom_vol_target,
        "default_params": {"lookbacks": (21, 63, 126), "target_vol": 0.15, "vol_window": 63},
        "grid": {"target_vol": [0.10, 0.15, 0.20], "vol_window": [21, 63]},
        "asset_class": "any",
        "live": True,
    },
    "rsi2_trend_reversal": {
        "name": "RSI-2 Trend Reversal",
        "description": "Buy 2-period RSI washouts above the 200-day average, exit on recovery.",
        "func": rsi2_trend_reversal,
        "default_params": {"rsi_entry": 10, "rsi_exit": 60, "trend_ma": 200, "max_hold": 5},
        "grid": {"rsi_entry": [5, 10, 15], "trend_ma": [100, 200]},
        "asset_class": "equity",
        "live": True,
    },
    "xsec_momentum": {
        "name": "Cross-Sectional Momentum",
        "description": "Hold the top-3 strongest names in the universe, equal weight, rebalanced weekly.",
        "panel_func": xsec_momentum,
        "default_params": {"lookback": 63, "rebalance_days": 5, "top_k": 3},
        "grid": {"lookback": [63, 126], "rebalance_days": [5, 21]},
        "asset_class": "equity",
        "live": True,
        "panel": True,
    },
    "pairs_statarb": {
        "name": "Pairs Stat Arb",
        "description": "Trade the stretched z-score of same-sector log-price spreads; long the cheap leg.",
        "panel_func": pairs_statarb,
        "default_params": {"window": 60, "entry": 2.0, "exit": 0.5},
        "grid": {"window": [40, 60, 90], "entry": [1.5, 2.0, 2.5]},
        "asset_class": "equity",
        "live": True,
        "panel": True,
    },
    # `research` keeps a rule out of the nightly review and the weekly sweep: its
    # signal is a file a person refreshes by hand, so a verdict recorded against
    # it tonight would be a verdict on yesterday's model. It is backtestable —
    # that is the point of it — but never proposable.
    "qlib_rank": {
        "name": "qlib Model Rank (research)",
        "description": "Hold the qlib model's top-scoring names from its walk-forward scores.",
        "panel_func": qlib_rank,
        "default_params": {"top_k": 5, "rebalance_days": 5, "min_score": 0.0},
        "grid": {"top_k": [3, 5, 10], "rebalance_days": [5, 21]},
        "asset_class": "equity",
        "live": False,
        "research": True,
        "panel": True,
    },
}


def base_id(strategy_id: str) -> str:
    """The registered rule behind a funded challenger (`breakout#2` → `breakout`)."""
    return str(strategy_id or "").split("#")[0]


def get_strategy(strategy_id: str) -> dict:
    """The spec for a rule, including a challenger funded by one of them.

    A challenger is the same function under a different name — the name is what
    carries its own bankroll and its own record — so it resolves to its parent's
    spec and everything downstream (the gate, the trial ledger, the exit rules)
    works on it unchanged.
    """
    if strategy_id in STRATEGIES:
        return STRATEGIES[strategy_id]
    base = base_id(strategy_id)
    if base != strategy_id and base in STRATEGIES:
        return STRATEGIES[base]
    raise KeyError(f"unknown strategy: {strategy_id}")


def expand_grid(grid: dict[str, list[float]]) -> tuple[list[str], list[dict]]:
    """Cartesian product of a param grid → (names, [param dicts])."""
    names = list(grid.keys())
    if not names:
        return [], [{}]
    combos = list(itertools.product(*grid.values()))
    return names, [dict(zip(names, values)) for values in combos]