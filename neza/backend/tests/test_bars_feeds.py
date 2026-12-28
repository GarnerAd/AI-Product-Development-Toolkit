"""Bars must come from the consolidated tape, with a safe fallback."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.services.market_data import bars


def _bars_payload(symbol: str, volume: float) -> dict:
    return {
        "bars": {
            symbol: [
                {"t": "2026-12-10T05:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": volume}
            ]
        }
    }


class _Response:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status
        self.text = ""

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "boom",
                request=httpx.Request("GET", "https://example.test"),
                response=httpx.Response(self.status_code),
            )

    def json(self) -> dict:
        return self._payload


class _Client:
    def __init__(self, router) -> None:
        self._router = router
        self.feeds: list[str] = []

    def __enter__(self) -> "_Client":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def get(self, url: str, params: dict | None = None) -> _Response:
        self.feeds.append((params or {}).get("feed", ""))
        return self._router((params or {}).get("feed"))


def _settings(bars_feed: str = "sip") -> SimpleNamespace:
    return SimpleNamespace(
        alpaca_api_key="key",
        alpaca_secret_key="secret",
        alpaca_bars_feed=bars_feed,
        alpaca_market_data_feed="iex",
        use_real_bars=True,
    )


def test_equity_bars_use_the_consolidated_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    """IEX volume is one venue's share; JNJ reads 322k there vs 7.85M consolidated."""
    monkeypatch.setattr(bars, "get_settings", lambda: _settings())
    client = _Client(lambda feed: _Response(_bars_payload("JNJ", 7_851_493)))
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    frames = bars._fetch(["JNJ"], days=30)

    assert client.feeds == ["sip"]
    assert frames["JNJ"]["volume"].iloc[-1] == pytest.approx(7_851_493)


def test_unentitled_feed_falls_back_and_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="sip"))
    client = _Client(
        lambda feed: _Response(_bars_payload("JNJ", 322_090))
        if feed == "iex"
        else _Response({}, status=403)
    )
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    frames = bars._fetch(["JNJ"], days=30)

    assert client.feeds == ["sip", "iex"]
    assert frames["JNJ"]["volume"].iloc[-1] == pytest.approx(322_090)


def test_no_fallback_when_the_feeds_are_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    client = _Client(lambda feed: _Response({}, status=403))
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    with pytest.raises(httpx.HTTPStatusError):
        bars._fetch(["JNJ"], days=30)

    assert client.feeds == ["iex"]


def _bar(t: str, close: float, volume: float) -> dict:
    return {"t": t, "o": close, "h": close, "l": close, "c": close, "v": volume}


def test_bars_are_read_across_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """A response is capped at 10k bars and hands back a cursor.

    Ignoring it returned 12 of 40 requested symbols: the rest of the universe
    was never fetched, so the gate scored a third of the names it thought it had.
    """
    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    pages = [
        {
            "bars": {"AAPL": [_bar("2026-12-09T05:00:00Z", 1.5, 100)]},
            "next_page_token": "page-2",
        },
        {
            "bars": {
                "AAPL": [
                    # the cursor repeats the bar it stopped on
                    _bar("2026-12-09T05:00:00Z", 1.5, 100),
                    _bar("2026-12-10T05:00:00Z", 2.5, 200),
                ],
                "MSFT": [_bar("2026-12-10T05:00:00Z", 3.5, 300)],
            },
            "next_page_token": None,
        },
    ]
    seen: list[dict] = []

    class PagedClient(_Client):
        def get(self, url: str, params: dict | None = None) -> _Response:
            seen.append(dict(params or {}))
            return _Response(pages[len(seen) - 1])

    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: PagedClient(None))

    frames = bars._fetch(["AAPL", "MSFT"], days=30)

    assert [page.get("page_token") for page in seen] == [None, "page-2"]
    assert set(frames) == {"AAPL", "MSFT"}
    # A repeated date at the page boundary is one row, not two.
    assert list(frames["AAPL"]["close"]) == [1.5, 2.5]
    assert frames["MSFT"]["volume"].iloc[-1] == pytest.approx(300)


OCC = "SLV270108C00039000"


class _RouteClient(_Client):
    """Records (url, params) so a test can see which endpoint was called."""

    def __init__(self, handler) -> None:
        super().__init__(None)
        self.calls: list[tuple[str, dict]] = []
        self._handler = handler

    def get(self, url: str, params: dict | None = None) -> _Response:
        self.calls.append((url, dict(params or {})))
        return self._handler(url, dict(params or {}))


def test_option_contracts_use_the_options_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """An OCC symbol in `/v2/stocks/bars` is a 400 for the whole call.

    That 400 discarded every other holding's history with it, which is how the
    portfolio screen came to say it had no usable price history for a book of
    equities that were fine.
    """

    def handler(url: str, params: dict) -> _Response:
        if url == bars.OPTIONS_BARS_URL:
            return _Response(_bars_payload(OCC, 12))
        if OCC in params["symbols"]:
            return _Response({}, status=400)
        return _Response(_bars_payload("AAPL", 100))

    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    client = _RouteClient(handler)
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    frames = bars._fetch(["AAPL", OCC], days=30)

    assert [(url, call["symbols"]) for url, call in client.calls] == [
        (bars.STOCKS_BARS_URL, "AAPL"),
        (bars.OPTIONS_BARS_URL, OCC),
    ]
    assert set(frames) == {"AAPL", OCC}


def test_one_bad_symbol_is_isolated_not_discarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rejected batch is retried symbol by symbol, keeping the good ones."""

    def handler(url: str, params: dict) -> _Response:
        symbols = params["symbols"]
        if "," in symbols:
            return _Response({}, status=400)
        if symbols == "BADX":
            return _Response({}, status=400)
        return _Response(_bars_payload(symbols, 100))

    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    client = _RouteClient(handler)
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    frames = bars._fetch(["AAPL", "BADX", "MSFT"], days=30)

    assert set(frames) == {"AAPL", "MSFT"}
    assert client.calls[0][1]["symbols"] == "AAPL,BADX,MSFT"
    assert [call["symbols"] for _, call in client.calls[1:]] == ["AAPL", "BADX", "MSFT"]


def test_a_dead_options_feed_never_costs_the_equity_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(url: str, params: dict) -> _Response:
        if url == bars.OPTIONS_BARS_URL:
            return _Response({}, status=403)
        return _Response(_bars_payload("AAPL", 100))

    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: _RouteClient(handler))

    frames = bars._fetch(["AAPL", OCC], days=30)

    assert set(frames) == {"AAPL"}


def test_isolation_gives_up_when_it_is_not_one_bad_symbol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Six rejections in a row means the request is wrong, not the ticker."""

    monkeypatch.setattr(bars, "get_settings", lambda: _settings(bars_feed="iex"))
    client = _RouteClient(lambda url, params: _Response({}, status=400))
    monkeypatch.setattr(bars.httpx, "Client", lambda **kwargs: client)

    with pytest.raises(httpx.HTTPStatusError):
        bars._fetch([f"BAD{n}" for n in range(10)], days=30)

    assert len(client.calls) == 1 + bars.MAX_ISOLATION_FAILURES

