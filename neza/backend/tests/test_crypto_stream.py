"""Unit tests for the polled Alpaca crypto feed and its chips (no network calls)."""
from __future__ import annotations

import pytest

from app.config import Settings
from app.services.market_data import crypto_stream as crypto_module
from app.services.market_data import fallback
from app.services.market_data.alpaca_stream import LiveQuoteCache, epoch_from_iso
from app.services.market_data.crypto_stream import AlpacaCryptoFeed
from app.services.market_data.provider import MarketDataProvider
from app.services.market_data.universes import CHIPS, CRYPTO_CHIPS


def _feed() -> tuple[AlpacaCryptoFeed, LiveQuoteCache]:
    cache = LiveQuoteCache()
    return AlpacaCryptoFeed(cache=cache), cache


def test_ingest_maps_price_and_previous_close() -> None:
    feed, cache = _feed()

    feed._ingest(
        {
            "snapshots": {
                "BTC/USD": {
                    "latestTrade": {"p": 47691.5},
                    "prevDailyBar": {"c": 46935.143},
                }
            }
        }
    )

    quote = cache.get("BTC/USD")
    assert quote is not None
    assert quote.price == pytest.approx(47691.5)
    assert quote.change_pct == pytest.approx(1.612, abs=0.01)


def test_ingest_accepts_flat_payload() -> None:
    """Some responses are not wrapped in a "snapshots" key."""
    feed, cache = _feed()

    feed._ingest({"ETH/USD": {"latestTrade": {"p": 1463.9}}})

    quote = cache.get("ETH/USD")
    assert quote is not None
    assert quote.price == pytest.approx(1463.9)
    # No previous close means no day-change claim rather than a fake zero.
    assert quote.change_pct == 0.0


def test_ingest_ignores_malformed_rows() -> None:
    feed, cache = _feed()

    feed._ingest({"BTC/USD": "not-a-dict", "ETH/USD": {"latestTrade": {"p": "oops"}}})
    feed._ingest({"snapshots": {"SOL/USD": {"dailyBar": {"c": 57.8993}}}})

    assert cache.get("BTC/USD") is None
    assert cache.get("ETH/USD") is None
    # dailyBar is an acceptable fallback when there is no latest trade.
    assert cache.get("SOL/USD") is not None


def test_ingest_uses_the_trade_timestamp_not_poll_time() -> None:
    """A stale upstream print must look stale, not fresh because we just polled."""
    feed, cache = _feed()

    feed._ingest(
        {
            "snapshots": {
                "BTC/USD": {
                    "latestTrade": {"p": 47691.5, "t": "1970-01-01T00:01:00Z"},
                }
            }
        }
    )

    quote = cache.get("BTC/USD")
    assert quote is not None
    assert quote.updated_at == pytest.approx(60.0)


def test_epoch_from_iso_handles_alpaca_timestamps() -> None:
    assert epoch_from_iso("1970-01-01T00:00:10Z") == pytest.approx(10.0)
    assert epoch_from_iso("2026-12-12T10:31:23.770384426Z") is not None
    assert epoch_from_iso(None) is None
    assert epoch_from_iso("nonsense") is None


def test_symbol_list_keeps_pair_form() -> None:
    """Only PAIR/USD entries survive, de-duplicated and upper-cased."""
    settings = Settings(alpaca_crypto_symbols="btc/usd, ETH/USD ,bad,ETH/USD")

    assert settings.alpaca_crypto_symbol_list == ["BTC/USD", "ETH/USD"]


def test_poll_ingests_and_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    feed, cache = _feed()

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"snapshots": {"XRP/USD": {"latestTrade": {"p": 0.781613}}}}

    monkeypatch.setattr(crypto_module.httpx, "get", lambda *a, **k: _Response())

    feed.poll()

    assert cache.get("XRP/USD") is not None
    assert feed.stats["polls"] == 1


def test_ticker_chips_append_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    # Fresh cache so a real feed in another test cannot leak a price in.
    monkeypatch.setattr(crypto_module, "_crypto_cache", LiveQuoteCache())

    provider = MarketDataProvider()
    needed = [sym for _, _, sym in CHIPS] + [sym for _, _, sym in CRYPTO_CHIPS]
    series = {sym: fallback.synthetic_close(sym) for sym in needed}
    monkeypatch.setattr(provider, "_series", lambda tickers: (series, "fallback"))

    crypto_module.get_crypto_quote_cache().update("BTC/USD", 111111.0, previous_close=100000.0)

    chips = provider.ticker_chips()

    assert len(chips) == len(CHIPS) + len(CRYPTO_CHIPS)
    assert [c.symbol for c in chips[: len(CHIPS)]] == [display for display, _, _ in CHIPS]
    btc = next(c for c in chips if c.symbol == "BTC/USD")
    assert btc.price == pytest.approx(111111.0)
    assert btc.change_pct == pytest.approx(11.111)
