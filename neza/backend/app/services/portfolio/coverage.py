"""Which holdings a risk number was *not* measured on, and how much they matter.

VaR, beta and the crisis stress rows are computed on the holdings that have
enough daily closes to align. Everything else — an option contract three weeks
from listing, a symbol the venue will not serve — silently vanished from the
table, so a book showing 87% of NAV covered by the numbers read as fully
covered. This names the remainder in the note instead.
"""
from __future__ import annotations

import pandas as pd

# Name at most this many in the sentence; the rest becomes a count, because a
# note that lists twelve symbols is a note nobody reads.
NOTE_LIMIT = 3


def excluded(
    positions: list[tuple[str, float]],
    closes: dict[str, pd.Series],
    nav: float,
    min_obs: int,
) -> list[dict]:
    """Holdings that cannot join the risk sample, heaviest first.

    `positions` is (bars symbol, market value) — the symbol the price history is
    keyed on, not the broker's raw one, so an option shows as OCC and crypto as
    PAIR/USD, which is what the note has to name.
    """
    rows: list[dict] = []
    for symbol, market_value in positions:
        series = closes.get(symbol)
        bars = 0 if series is None else len(series)
        if bars >= min_obs:
            continue
        rows.append(
            {
                "symbol": symbol,
                "bars": bars,
                "pct_of_nav": round(market_value / nav, 4) if nav > 0 else None,
                "reason": "no price history" if bars == 0 else f"only {bars} daily bars, {min_obs} needed",
            }
        )
    rows.sort(key=lambda row: abs(row["pct_of_nav"] or 0.0), reverse=True)
    return rows


def excluded_note(rows: list[dict], lead: str = "Not in these numbers") -> str:
    """One sentence naming what was left out, or "" when nothing was."""
    if not rows:
        return ""
    parts: list[str] = []
    for row in rows[:NOTE_LIMIT]:
        pct = row["pct_of_nav"]
        share = f"{abs(pct) * 100:.0f}% of NAV" if pct is not None else "size unknown"
        parts.append(f"{row['symbol']} ({share} — {row['reason']})")
    text = f"{lead}: " + "; ".join(parts)
    rest = len(rows) - len(parts)
    if rest > 0:
        text += f"; and {rest} more"
    return text + "."
