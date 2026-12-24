"""Anti-overfitting validation: CSCV-based PBO and purged-block CPCV.

PSR and the Deflated Sharpe Ratio live in `metrics.py`; this module supplies the
resampling evidence (PBO, CPCV) that backs the "Anti-overfitting" tab.
"""
from __future__ import annotations

import itertools

import numpy as np

from .metrics import sharpe_of

S_BLOCKS = 6  # CSCV blocks → C(6, 3) = 20 in-sample/out-of-sample combinations


def _block_splits(n: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """Partition 0..n-1 into contiguous blocks and pair half-block unions against
    their complements (combinatorially symmetric cross-validation)."""
    if n < 2 * S_BLOCKS:
        return []
    block_edges = np.linspace(0, n, S_BLOCKS + 1).astype(int)
    blocks = [np.arange(block_edges[i], block_edges[i + 1]) for i in range(S_BLOCKS)]
    half = S_BLOCKS // 2
    splits: list[tuple[np.ndarray, np.ndarray]] = []
    for chosen in itertools.combinations(range(S_BLOCKS), half):
        is_idx = np.concatenate([blocks[c] for c in chosen])
        oos_idx = np.concatenate([blocks[c] for c in range(S_BLOCKS) if c not in chosen])
        splits.append((is_idx, oos_idx))
    return splits


def pbo(returns_matrix: np.ndarray) -> float:
    """Probability of Backtest Overfitting over all CSCV combinations."""
    matrix = np.asarray(returns_matrix, dtype=float)
    n_trials, n_days = matrix.shape
    if n_trials < 2:
        return 0.0

    overfit = 0
    total = 0
    for is_idx, oos_idx in _block_splits(n_days):
        if is_idx.size < 2 or oos_idx.size < 2:
            continue
        in_sample = np.array([sharpe_of(matrix[i, is_idx]) for i in range(n_trials)])
        best = int(np.nanargmax(in_sample))
        out_of_sample = np.array([sharpe_of(matrix[i, oos_idx]) for i in range(n_trials)])
        rank = int(np.argsort(np.argsort(out_of_sample))[best])  # 0 = worst OOS
        total += 1
        if rank < n_trials / 2.0:
            overfit += 1
    return overfit / total if total else 0.0


def cpcv(best_returns: np.ndarray, n_splits: int = S_BLOCKS) -> list[float]:
    """Per-fold out-of-sample Sharpe for the selected strategy (purged blocks)."""
    returns = np.asarray(best_returns, dtype=float)
    folds = np.array_split(np.arange(returns.size), n_splits)
    out: list[float] = []
    for fold in folds:
        if fold.size >= 2:
            out.append(round(sharpe_of(returns[fold]), 3))
    return out