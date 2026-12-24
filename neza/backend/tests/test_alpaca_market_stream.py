from __future__ import annotations

from app.services.market_data.alpaca_stream import AlpacaMarketDataStream, LiveQuoteCache


def test_live_quote_change_uses_previous_close() -> None:
    cache = LiveQuoteCache()
    cache.update("spy", 510.0, previous_close=500.0, updated_at=123.0)

    quote = cache.get("SPY")

    assert quote is not None
    assert quote.price == 510.0
    assert quote.change_pct == 2.0
    assert quote.updated_at == 123.0


def test_trade_message_updates_cached_price_and_keeps_daily_reference() -> None:
    cache = LiveQuoteCache()
    cache.update("AAPL", 200.0, previous_close=195.0)
    stream = AlpacaMarketDataStream(cache=cache)

    stream._handle_payload('[{"T":"t","S":"AAPL","p":201.5}]')

    quote = cache.get("AAPL")
    assert quote is not None
    assert quote.price == 201.5
    assert quote.previous_close == 195.0
    assert quote.change_pct == round((201.5 / 195.0 - 1.0) * 100.0, 3)


def test_non_trade_messages_do_not_change_the_quote_cache() -> None:
    cache = LiveQuoteCache()
    stream = AlpacaMarketDataStream(cache=cache)

    stream._handle_payload('[{"T":"subscription","trades":["SPY"]}]')

    assert cache.snapshot() == {}