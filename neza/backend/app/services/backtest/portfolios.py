"""Compose books: one rule's target weights, or several on the same capital.

A *book* is a date x symbol frame of target weights in the convention
`strategies.py` and the engine already use: a row states the book at that
session's close, the engine holds `targets.shift(1)`, and a date the book
leaves out carries its previous target forward. Every panel rule in the
registry returns one already; the single-name rules return one series per
symbol and are lifted onto the panel by `sleeve`.

There are two honest ways to put two rules on one account, and the difference
between them is the question "does this rule add anything alongside the ones
that already trade":

* `blend([a, b], [w, 1 - w])` — one normal position split between the rules.
  Gross never exceeds the budget handed in: "half the book in momentum, half
  in the model".
* `add(a, b)` — each rule keeps its own normal position, so gross runs to the
  number of rules and a name both want is stated twice. This is what the live
  basket path does: `Orchestrator._run_basket_leg` sizes every leg as
  `weight / gross` of *one* normal position per rule, and a later order on a
  name already held adds to it. Note what the engine then does with it:
  `run_panel` clips each *symbol's* weight to [-1, 1], so a name both want is
  held once in a backtest of that book, where the live path would carry two
  positions in it. An additive backtest therefore understates the overlap.

Only the book is composed here — no costs, no caps, no shifting. `run_panel`
turns a book into returns without normalising anything (it clips a per-symbol
weight to [-1, 1] and charges turnover), so an additive book stays additive.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import numpy as np
import pandas as pd


def sleeve(
    func: Callable[[pd.Series, dict], pd.Series],
    closes: Mapping[str, pd.Series],
    params: dict | None = None,
    slots: float | None = None,
) -> pd.DataFrame:
    """Lift a single-name rule onto the panel: the names it wants, one name's size.

    The rule is asked about each symbol on that symbol's own series, and the
    names it answers positively are the sleeve's book that session, each at
    `1 / slots` — one name's worth of the book. `slots` defaults to the rule's
    own breadth, the median number of names it wants, so the sleeve averages
    one normal position without being re-weighted by the count every time a
    name enters or leaves: the live path gives every name its own position and
    its own size (`exit_plan.build`), so a name joining does not touch the names
    already held, whereas dividing by the count on each bar would re-weight
    every leg on every change and charge a book's worth of turnover for it.

    A bar where the rule wants more names than its usual breadth is *spread*
    over them rather than levered up: the sleeve never exceeds one normal
    position, because the live path's risk caps and one-order-per-tick pacing
    would not let a single rule pyramid into several either.

    Two things the rule computes are deliberately not carried:

    * a non-positive answer is nothing, because execution buys rather than
      shorts (`StrategyAgent.propose_basket` drops a short leg instead of
      turning it into a long), so the short side is not a position this book
      can hold;
    * the rule's own magnitude is not carried either — a name reaches
      execution with a direction and a confidence, and `exit_plan.build`
      sizes it, so what the book receives is a set of names.
    """
    params = dict(params or {})
    books: dict[str, pd.Series] = {}
    index: pd.Index | None = None
    for symbol, close in closes.items():
        series = pd.Series(close, dtype=float).sort_index()
        signal = pd.Series(func(series, params), index=series.index, dtype=float)
        books[symbol] = signal
        index = signal.index if index is None else index.union(signal.index)

    if index is None:
        return pd.DataFrame()

    wanted = pd.DataFrame(
        {symbol: signal.reindex(index).fillna(0.0) > 0.0 for symbol, signal in books.items()},
        index=index,
    ).astype(float)

    if slots is None:
        counts = wanted.sum(axis=1)
        slots = float(counts.median()) if counts.any() else 0.0
    if slots <= 0.0:
        return wanted * 0.0  # a rule that never wants anything is cash throughout

    counts = wanted.sum(axis=1)
    per_name = 1.0 / np.maximum(float(slots), counts)
    return wanted.mul(per_name, axis=0)


def blend(
    books: Sequence[pd.DataFrame],
    weights: Sequence[float] | None = None,
) -> pd.DataFrame:
    """Sum books into one, optionally weighted — a shared budget.

    Each book is carried forward onto the union of dates before the sum, so a
    sparse book states the target it was holding, as the engine would. With
    weights summing to 1 the result is one normal position split between the
    books; with weights all 1 it is `add`.
    """
    books = list(books)
    if not books:
        raise ValueError("blend needs at least one book")
    weights = [1.0] * len(books) if weights is None else [float(w) for w in weights]
    if len(weights) != len(books):
        raise ValueError(f"{len(weights)} weights for {len(books)} books")

    index = books[0].index
    columns = books[0].columns
    for book in books[1:]:
        index = index.union(book.index)
        columns = columns.union(book.columns)

    out = pd.DataFrame(0.0, index=index, columns=columns)
    for book, weight in zip(books, weights):
        if weight == 0.0:
            continue
        aligned = book.reindex(index=index, columns=columns).ffill().fillna(0.0)
        out = out + weight * aligned
    return out


def add(*books: pd.DataFrame) -> pd.DataFrame:
    """Every book at full size: the additive-sleeves composition."""
    return blend(list(books))


def gross(book: pd.DataFrame) -> pd.Series:
    """Exposure per bar: the absolute weight the book carries that session."""
    if book.empty:
        return pd.Series(dtype=float)
    return book.abs().sum(axis=1)


def held_share(book: pd.DataFrame) -> float:
    """Share of bars the book carries any exposure at all (one minus cash time)."""
    exposure = gross(book)
    if exposure.empty:
        return 0.0
    return float((exposure > 0.0).mean())
