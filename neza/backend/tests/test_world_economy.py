"""The Global Economy screen used to draw numbers nobody published.

`mockValue()` built GDP out of a sine wave, the chord diagram's "trade flows"
were `Math.sin(i * 1.7 + j * 0.9)`, and the footer admitted it. These tests pin
the two keyless feeds that replaced it — the IMF WEO document the series is
parsed from and the UN Comtrade matrix the chords are drawn from — plus what
happens when either is unreachable: the last real snapshot marked `cached`, and
nothing at all when there is no snapshot to replay.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.routes import economy as economy_routes
from app.services.market_data import world_economy as we
from app.services.market_data.yfinance_client import ProviderUnavailable


@pytest.fixture(autouse=True)
def _private_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Fresh in-process cache and a private snapshot file per test."""
    monkeypatch.setattr(we, "_SNAPSHOT_PATH", tmp_path / "world_economy.json")
    we._cache.clear()
    yield
    we._cache.clear()


def _doc(code: str, rows: dict) -> dict:
    """A DataMapper document as the API returns it."""
    return {"values": {code: rows}}


def _imf_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer every indicator request with two countries and a bystander."""
    rows = {"USA": {"1995": 7.6, "2024": 29.4}, "CHN": {"2024": 18.9}, "SDN": {"2024": 1.0}}

    def fake(url: str, params: dict[str, str] | None = None) -> dict:
        return _doc(url.rsplit("/", 1)[-1], rows)

    monkeypatch.setattr(we, "_get_json", fake)


def _outage(url: str, params: dict[str, str] | None = None) -> dict:
    raise ProviderUnavailable(f"{url} failed: offline")


def test_gdp_arrives_in_dollars_not_billions(monkeypatch: pytest.MonkeyPatch) -> None:
    """WEO quotes GDP in billions; the screen labels it "GDP (current US$)"."""
    _imf_rows(monkeypatch)
    doc = we.indicators()
    gdp = doc["indicators"]["gdp"]["values"]

    assert doc["source"] == "imf-weo"
    assert gdp["USA"]["2024"] == pytest.approx(29.4e9)
    assert doc["indicators"]["inflation"]["unit"] == "%"
    # DataMapper answers with every country on earth; the screen draws only its own.
    assert "SDN" not in gdp
    assert [c["iso3"] for c in doc["countries"]] == [c["iso3"] for c in we.COUNTRIES]


def test_a_missing_observation_is_left_out_rather_than_zeroed() -> None:
    """DataMapper writes a gap as null or ""; a zero would read as a measurement."""
    raw = _doc("NGDPD", {"USA": {"2024": None, "2023": "", "2022": 25.0}})
    rows = we._parse_imf("NGDPD", raw, 1e9)

    assert rows["USA"] == {"2022": pytest.approx(25.0e9)}


def test_the_latest_year_is_the_last_completed_one() -> None:
    """The WEO ships projections six years out; those are not measurements."""
    current = datetime.now(timezone.utc).year
    values = {"USA": {str(current - 1): 1.0, str(current): 2.0, str(current + 4): 3.0}}
    assert we._latest_year(values) == current - 1


def test_twenty_countries_are_one_comtrade_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The preview caps a response at 500 rows — 20×20 stays under it in one call."""
    calls: list[dict[str, str]] = []

    def fake(url: str, params: dict[str, str] | None = None) -> dict:
        calls.append(params or {})
        return {"data": []}

    monkeypatch.setattr(we, "_get_json", fake)
    we._trade_year(2024)

    assert len(calls) == 1
    params = calls[0]
    assert len(params["reporterCode"].split(",")) == len(we.COUNTRIES)
    assert len(params["partnerCode"].split(",")) == len(we.COUNTRIES)
    assert params["period"] == "2024"
    assert params["flowCode"] == "X" and params["cmdCode"] == "TOTAL"


def test_the_matrix_maps_m49_codes_back_to_iso3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Comtrade speaks M49 and the screen speaks ISO3, and the junk rows are real."""
    rows = [
        {"reporterCode": 842, "partnerCode": 156, "primaryValue": 5e11},
        {"reporterCode": 842, "partnerCode": 842, "primaryValue": 1e9},  # self
        {"reporterCode": 842, "partnerCode": 0, "primaryValue": 9e11},  # World, not a partner
        {"reporterCode": 842, "partnerCode": 156, "primaryValue": None},  # reported nothing
        {"reporterCode": 999, "partnerCode": 156, "primaryValue": 5e9},  # not on the screen
    ]

    monkeypatch.setattr(we, "_get_json", lambda url, params=None: {"data": rows})
    doc = we._trade_year(2024)

    assert doc["flows"] == [{"reporter": "USA", "partner": "CHN", "value": pytest.approx(5e11)}]
    assert doc["source"] == "un-comtrade" and doc["year"] == 2024


def test_trade_without_a_year_takes_the_latest_year_with_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Comtrade publishes months after a year closes: don't label an empty chart."""
    current = datetime.now(timezone.utc).year
    asked: list[str] = []
    rows = [{"reporterCode": 842, "partnerCode": 156, "primaryValue": 1e11}]

    def fake(url: str, params: dict[str, str] | None = None) -> dict:
        asked.append((params or {}).get("period", ""))
        return {"data": [] if asked[-1] == str(current - 1) else rows}

    monkeypatch.setattr(we, "_get_json", fake)
    doc = we.trade()

    assert doc["year"] == current - 2
    assert asked == [str(current - 1), str(current - 2)]


def test_the_second_request_is_answered_from_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Six indicator documents is the whole screen — a year change asks nobody."""
    calls: list[str] = []

    def fake(url: str, params: dict[str, str] | None = None) -> dict:
        calls.append(url)
        return _doc(url.rsplit("/", 1)[-1], {"USA": {"2024": 29.4}})

    monkeypatch.setattr(we, "_get_json", fake)
    we.indicators()
    first = len(calls)
    we.indicators()

    assert first == len(we.INDICATORS)
    assert len(calls) == first


def test_an_outage_replays_the_snapshot_marked_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stale real numbers beat invented ones, as long as they say they are stale."""
    _imf_rows(monkeypatch)
    live = we.indicators()

    we._cache.clear()
    monkeypatch.setattr(we, "_get_json", _outage)
    cached = we.indicators()

    assert cached["source"] == "cached"
    assert cached["indicators"] == live["indicators"]
    assert cached["as_of"] == live["as_of"]


def test_no_network_and_no_snapshot_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """With nothing to replay the answer is "no data", not today's guess."""
    monkeypatch.setattr(we, "_get_json", _outage)
    with pytest.raises(ProviderUnavailable):
        we.indicators()
    with pytest.raises(ProviderUnavailable):
        we.trade(2024)


def test_the_route_turns_an_outage_into_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(we, "_get_json", _outage)
    with pytest.raises(HTTPException) as exc:
        economy_routes.indicators()
    assert exc.value.status_code == 503

    with pytest.raises(HTTPException) as exc:
        economy_routes.trade(year=2024)
    assert exc.value.status_code == 503


def test_the_route_serves_every_indicator(monkeypatch: pytest.MonkeyPatch) -> None:
    _imf_rows(monkeypatch)
    body = economy_routes.indicators()
    assert set(body["indicators"]) == set(we.INDICATORS)


def test_the_screen_no_longer_invents_its_numbers() -> None:
    """mockValue() and the "simulated series" footer are gone for good."""
    screen = Path(__file__).resolve().parents[2] / "frontend" / "src" / "screens" / "GlobalEconomy.tsx"
    if not screen.exists():  # backend shipped without the frontend source
        pytest.skip("frontend sources are not part of this checkout")
    source = screen.read_text(encoding="utf-8")

    assert "mockValue" not in source
    assert "simulated" not in source.lower()
    assert ".economyIndicators()" in source and ".economyTrade()" in source


def test_every_country_the_backend_reports_on_has_an_outline_to_draw() -> None:
    """The map's geometry table is the one list neither feed can supply.

    IMF keys countries by ISO3, Comtrade by UN M49 and Natural Earth's polygons
    by numeric code, so `ISO_NUMERIC` in `worldMap.ts` is written out by hand.
    Add a country to COUNTRIES and forget it there and the data arrives while
    the map draws nothing for it — silent, because the map simply has no path
    to shade. Pin the two lists to each other, and the codes to being distinct:
    a copy-pasted numeric would draw one country twice and leave another blank.
    """
    sources = Path(__file__).resolve().parents[2] / "frontend" / "src"
    table = sources / "lib" / "worldMap.ts"
    screen = sources / "screens" / "GlobalEconomy.tsx"
    if not table.exists() or not screen.exists():
        pytest.skip("frontend sources are not part of this checkout")

    geometry = dict(re.findall(r"([A-Z]{3}): '(\d{3})'", table.read_text(encoding="utf-8")))

    assert set(geometry) == {c["iso3"] for c in we.COUNTRIES}
    assert len(set(geometry.values())) == len(geometry)
    # The screen still shades those outlines, rather than the bubbles they replaced.
    assert "COUNTRY_SHAPES" in screen.read_text(encoding="utf-8")
