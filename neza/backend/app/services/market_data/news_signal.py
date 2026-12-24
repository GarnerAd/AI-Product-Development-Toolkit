"""Per-symbol news scoring: what the headlines say about *this* name.

The analyst has always fetched headlines, but the only consumer was a prose
summary that landed in the rationale string. It looked like the agents were
reading the news while, in fact, no headline could ever change a decision.

This module turns the same batch of headlines into a number per instrument:

* a score in [-1, +1] from finance-specific bullish/bearish vocabulary, counted
  only in headlines that actually mention the symbol or its company name —
  otherwise a story about the Fed would be counted against all sixteen names;
* an event flag for headline types that make a stop unreliable (earnings, legal
  action, trading halt, insolvency, exchange hack). A position can gap straight
  through its stop on those, so a fresh entry is refused rather than sized.

Keyword scoring is the default because it is deterministic (so the tests can
pin it), free, and needs no model download. When `news_sentiment_backend`
names a model, `signals()` swaps the keyword counts for FinBERT polarity per
headline — the interface stays the same, and any model error degrades back to
the keyword path. The LLM still writes the global tone summary.
"""
from __future__ import annotations

import re
from typing import Callable

# Words that mean "good for the equity" in market copy.
BULLISH = (
    "beat", "beats", "upgrade", "upgraded", "surge", "surges", "soar", "soars",
    "rally", "rallies", "record high", "record profit", "strong", "growth",
    "raises guidance", "guidance raise", "outperform", "buy rating", "expands",
    "breakthrough", "approval", "approved", "wins", "win", "partnership",
    "buyback", "dividend hike", "tops estimates", "accelerating", "inflows",
    "all-time high", "momentum", "bullish", "adoption", "institutional",
)

# Words that mean "bad for the equity".
BEARISH = (
    "miss", "misses", "downgrade", "downgraded", "plunge", "plunges", "slump",
    "slides", "falls", "tumble", "tumbles", "weak", "cuts guidance",
    "guidance cut", "layoffs", "underperform", "sell rating", "loss", "losses",
    "lawsuit", "sued", "probe", "investigation", "recall", "outflows",
    "bearish", "warning", "warns", "recession", "selloff", "sell-off",
    "bankruptcy", "default", "fraud", "halted", "delisting", "hack", "exploit",
    "breach", "short seller", "class action", "antitrust", "sanctions",
)

# Event vocabulary -> label. These are the headlines that can move a name
# through its stop in one print, so they block *new* entries.
_EVENTS: dict[str, tuple[str, ...]] = {
    "earnings": ("earnings", "quarterly results", "q1 ", "q2 ", "q3 ", "q4 ", "reports results"),
    "legal": ("lawsuit", "class action", "investigation", "probe", "antitrust", "sec charges"),
    "halt": ("trading halt", "halted", "suspended", "delisting"),
    "solvency": ("bankruptcy", "chapter 11", "insolvency", "default"),
    "security": ("hack", "exploited", "exploit", "breach", "stolen funds"),
}

# Ticker/company aliases. A headline has to mention one of these to be counted
# for the symbol; matching on the ticker alone misses "Apple" and "Bitcoin".
ALIASES: dict[str, tuple[str, ...]] = {
    "AAPL": ("aapl", "apple"),
    "MSFT": ("msft", "microsoft"),
    "NVDA": ("nvda", "nvidia"),
    "META": ("meta", "facebook", "instagram"),
    "GOOGL": ("googl", "google", "alphabet"),
    "TSLA": ("tsla", "tesla", "elon musk"),
    "AMZN": ("amzn", "amazon"),
    "PG": ("pg", "procter", "procter & gamble"),
    "KO": ("ko", "coca-cola", "coca cola"),
    "JPM": ("jpm", "jpmorgan", "jp morgan"),
    "V": ("visa",),
    "BAC": ("bac", "bank of america"),
    "XOM": ("xom", "exxon"),
    "CVX": ("cvx", "chevron"),
    "JNJ": ("jnj", "johnson & johnson", "johnson and johnson"),
    "PFE": ("pfe", "pfizer"),
    "BTC/USD": ("btc", "bitcoin"),
    "ETH/USD": ("eth", "ethereum", "ether"),
    "SOL/USD": ("sol", "solana"),
    "XRP/USD": ("xrp", "ripple"),
    # ETF sleeves from the expanded tradable universe: the ticker alone almost
    # never appears in a title, so each fund gets the asset/region names its
    # headlines actually use. Phrases are chosen so they do not fire on
    # lookalikes ("gold" must not match "Goldman", "the euro" not "Europe").
    "SPY": ("spy", "s&p 500", "spdr s&p", "the s&p"),
    "QQQ": ("qqq", "nasdaq", "invesco qqq"),
    "DIA": ("dia", "dow jones", "dow industrials", "the dow"),
    "IWM": ("iwm", "russell 2000", "small caps"),
    "GLD": ("gld", "gold", "spdr gold"),
    "SLV": ("slv", "silver", "ishares silver"),
    "USO": ("uso", "wti", "crude oil"),
    "UNG": ("ung", "natural gas"),
    "DBC": ("dbc", "commodities index", "invesco db commodity"),
    "DBA": ("dba", "agriculture fund", "agricultural commodities"),
    "UUP": ("uup", "dollar index", "u.s. dollar", "greenback"),
    "FXE": ("fxe", "the euro", "euros"),
    "FXY": ("fxy", "japanese yen", "the yen"),
    "FXB": ("fxb", "british pound", "sterling", "pound sterling"),
    "FXF": ("fxf", "swiss franc"),
    "FXA": ("fxa", "australian dollar", "aussie"),
    "FXC": ("fxc", "canadian dollar", "loonie"),
    "EWC": ("ewc", "canadian stocks", "tsx"),
    "EWU": ("ewu", "u.k. stocks", "british stocks", "ftse", "united kingdom"),
    "EZU": ("ezu", "eurozone", "european stocks"),
    "EWJ": ("ewj", "japanese stocks", "nikkei", "japan stocks"),
    "FXI": ("fxi", "china stocks", "chinese stocks"),
    "EWY": ("ewy", "south korea", "korean stocks", "kospi"),
    "EWA": ("ewa", "australian stocks"),
    "ADA/USD": ("ada", "cardano"),
    "DOGE/USD": ("doge", "dogecoin"),
    "AVAX/USD": ("avax", "avalanche"),
}

# A two-letter ticker ("V", "PG", "KO") matches as a substring of half the
# English language, so short tickers are matched as whole words only.
def _aliases(symbol: str) -> tuple[str, ...]:
    direct = ALIASES.get(symbol.upper())
    if direct:
        return direct
    return (symbol.replace("/", "").lower(), symbol.split("/")[0].lower())


def _mentions(text: str, alias: str) -> bool:
    # Whole-word matching for every alias: a two-letter ticker ("V") would
    # otherwise match half the English language, and a bare word like "gold"
    # must not fire on "Goldman" or "euro" on "Europe".
    return re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text) is not None


def _count(text: str, words: tuple[str, ...]) -> int:
    return sum(1 for w in words if w in text)


def _get_model_scorer() -> Callable[[list[str]], list[float]] | None:
    """The configured sentiment model's per-text scorer, or None for keywords.

    Imported lazily so a missing optional dependency (onnxruntime/tokenizers)
    or an unconfigured backend leaves the deterministic keyword path in place.
    """
    try:
        from .news_sentiment import get_scorer
    except Exception:  # noqa: BLE001 — the keyword path needs no model at all
        return None
    return get_scorer()


def signals(
    headlines: list[str],
    symbols: list[str],
    tagged: dict[str, list[str]] | None = None,
) -> tuple[dict[str, float], dict[str, str]]:
    """Return ({symbol: score in [-1,1]}, {symbol: event label}).

    `tagged` maps each symbol to the headlines a provider has already
    attributed to it (Alpaca tags stories with the tickers they mention);
    those count for the symbol even when the title never spells the ticker or
    the company name. The union of the tagged rows and the alias-text matches
    across the pooled `headlines` list is what gets scored.

    A symbol absent from both dicts had no headline mention at all, which is
    different from a neutral score: no news is not good news, it is silence.
    """
    scores: dict[str, float] = {}
    flags: dict[str, str] = {}
    if not headlines and not tagged:
        return scores, flags
    tagged = tagged or {}

    # Raw headlines by lowercase key, so text matching sees one canonical copy
    # while the model sees the original capitalisation.
    by_lower: dict[str, str] = {}
    for h in headlines:
        if h and h.lower() not in by_lower:
            by_lower[h.lower()] = h
    lowered_pool = list(by_lower)

    scorer = _get_model_scorer()

    for symbol in symbols:
        hits: list[str] = []
        seen: set[str] = set()
        for h in tagged.get(symbol, []) or []:
            if h and h.lower() not in seen:
                seen.add(h.lower())
                hits.append(h)
        for alias in _aliases(symbol):
            for lo in lowered_pool:
                if lo in seen or not _mentions(lo, alias):
                    continue
                seen.add(lo)
                hits.append(by_lower[lo])
        if not hits:
            continue

        polarities = None
        if scorer is not None:
            try:
                got = [float(p) for p in scorer(hits)]
            except Exception:  # noqa: BLE001 — a model hiccup must not halt the loop
                got = []
            if got and len(got) == len(hits):
                polarities = got

        if polarities is not None:
            # One story, one vote: where a model is scoring, the mean
            # polarity decides rather than the volume of matched keywords.
            scores[symbol] = round(sum(polarities) / len(polarities), 3)
        else:
            positive = sum(_count(h.lower(), BULLISH) for h in hits)
            negative = sum(_count(h.lower(), BEARISH) for h in hits)
            total = positive + negative
            # Normalised by how much was said, so three mildly positive stories
            # do not outrank one strongly negative one simply by volume.
            scores[symbol] = round((positive - negative) / total, 3) if total else 0.0

        for label, words in _EVENTS.items():
            if any(_count(h.lower(), words) for h in hits):
                flags.setdefault(symbol, label)
                break

    return scores, flags
