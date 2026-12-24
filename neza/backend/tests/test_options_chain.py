"""Option chains: OCC symbol parsing, pagination and graceful degradation."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.services.market_data import options
from app.services.market_data.options import (
    OptionContract,
    _parse_occc,
    option_chain,
    option_chain_by_expiry,
)


class _Response:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "boom",
                request=httpx.Request("GET", "https://example.test"),
                response=httpx.Response(self.status_code),
            )

    def json(self) -> dict:
        return self._payload


def _snapshot(symbol: str, bid: float, ask: float, last: float | None = 1.0, volume: int | None = 10) -> dict:
    return {
        "latestQuote": {"bp": bid, "ap": ask, "bs": 5, "as": 7},
        "latestTrade": {"p": last},
        "dailyBar": {"v": volume},
    }


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    options._cache.clear()
    yield
    options._cache.clear()


def test_occ_symbol_parses_to_contract_components() -> None:
    contract = _parse_occc("SPY261223C00550000")

    assert contract is not None
    assert contract.underlying == "SPY"
    assert contract.expiry == "2026-12-23"
    assert contract.right == "call"
    assert contract.strike == pytest.approx(550.0)


def test_occ_symbol_handles_puts_and_cents() -> None:
    contract = _parse_occc("AAPL250117P00150500")

    assert contract is not None
    assert contract.underlying == "AAPL"
    assert contract.expiry == "2025-01-17"
    assert contract.right == "put"
    assert contract.strike == pytest.approx(150.5)


def test_occ_symbol_rejects_garbage() -> None:
    assert _parse_occc("SPY") is None
    assert _parse_occc("NOT-AN-OCC") is None
    assert _parse_occc("") is None


def test_chain_paginates_until_tokens_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 50-row page is one venue's slice; the chain needs every page."""
    pages = [
        {
            "snapshots": {"SPY261223C00550000": _snapshot("SPY261223C00550000", 1.0, 1.2)},
            "next_page_token": "page-2",
        },
        {
            "snapshots": {"SPY261223P00550000": _snapshot("SPY261223P00550000", 0.4, 0.5)},
        },
    ]
    seen: list[str | None] = []

    def fake_get(url: str, params: dict | None = None, headers: dict | None = None, timeout: float | None = None) -> _Response:
        seen.append((params or {}).get("page_token"))
        return _Response(pages[len(seen) - 1])

    monkeypatch.setattr(options, "get_settings", lambda: SimpleNamespace(alpaca_api_key="k", alpaca_secret_key="s"))
    monkeypatch.setattr(options.httpx, "get", fake_get)

    chain = option_chain("SPY")

    assert seen == [None, "page-2"]
    assert len(chain) == 2
    assert {c.right for c in chain} == {"call", "put"}


def test_chain_reads_quotes_and_sorts_by_expiry_then_strike(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "snapshots": {
            "SPY261223P00550000": _snapshot("SPY261223P00550000", 0.4, 0.5, last=0.45, volume=3),
            "SPY261223C00560000": _snapshot("SPY261223C00560000", 1.0, 1.2, last=1.1, volume=9),
            "SPY261223C00550000": _snapshot("SPY261223C00550000", 2.0, 2.2, last=2.1, volume=5),
        }
    }
    monkeypatch.setattr(options, "get_settings", lambda: SimpleNamespace(alpaca_api_key="k", alpaca_secret_key="s"))
    monkeypatch.setattr(options.httpx, "get", lambda *a, **k: _Response(payload))

    chain = option_chain("SPY")

    assert [c.symbol for c in chain] == [
        "SPY261223C00550000",
        "SPY261223C00560000",
        "SPY261223P00550000",
    ]
    call = chain[0]
    assert call.bid == pytest.approx(2.0)
    assert call.ask == pytest.approx(2.2)
    assert call.last == pytest.approx(2.1)
    assert call.volume == 5


def test_chain_groups_calls_and_puts_by_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "snapshots": {
            "SPY261223C00550000": _snapshot("SPY261223C00550000", 2.0, 2.2),
            "SPY261223P00550000": _snapshot("SPY261223P00550000", 0.4, 0.5),
        }
    }
    monkeypatch.setattr(options, "get_settings", lambda: SimpleNamespace(alpaca_api_key="k", alpaca_secret_key="s"))
    monkeypatch.setattr(options.httpx, "get", lambda *a, **k: _Response(payload))

    grouped = option_chain_by_expiry("SPY")

    exp = grouped["2026-12-23"]
    assert len(exp["call"]) == 1
    assert len(exp["put"]) == 1
    assert exp["call"][0]["strike"] == pytest.approx(550.0)
    assert exp["call"][0]["mid"] == pytest.approx(2.1)


def test_chain_outage_is_empty_not_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(options, "get_settings", lambda: SimpleNamespace(alpaca_api_key="k", alpaca_secret_key="s"))
    monkeypatch.setattr(options.httpx, "get", lambda *a, **k: _Response({}, status=403))

    assert option_chain("SPY") == []


def test_chain_ignores_contracts_for_a_different_underlying(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "snapshots": {
            "SPY261223C00550000": _snapshot("SPY261223C00550000", 2.0, 2.2),
            "QQQ261223C00550000": _snapshot("QQQ261223C00550000", 5.0, 5.2),
        }
    }
    monkeypatch.setattr(options, "get_settings", lambda: SimpleNamespace(alpaca_api_key="k", alpaca_secret_key="s"))
    monkeypatch.setattr(options.httpx, "get", lambda *a, **k: _Response(payload))

    chain = option_chain("SPY")

    assert [c.underlying for c in chain] == ["SPY"]
