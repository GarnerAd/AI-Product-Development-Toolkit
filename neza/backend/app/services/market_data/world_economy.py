"""Global Economy — IMF WEO indicators and UN Comtrade goods trade, keyless.

This screen used to invent everything it drew: `mockValue()` built GDP out of a
sine wave and the chord diagram's "trade flows" were `Math.sin(i * 1.7 + j * 0.9)`,
with a footer apologising for it. Two public APIs answer the same questions for
free and need no key:

* **IMF DataMapper** (`/external/datamapper/api/v1/<code>`) — one document per
  WEO indicator carrying every country and every year from 1980, so a single
  request per indicator is the whole series. The year slider and the play
  animation are client-side after the first load.
* **UN Comtrade public preview** — annual goods trade by reporter and partner.
  Both `reporterCode` and `partnerCode` accept comma lists, so the 20×19 matrix
  for one year is one request (~380 rows, inside the preview's 500-row ceiling).

Both feeds are annual, so the answers are cached for half a day and snapshotted
to disk: an offline or throttled afternoon serves the last real answer marked
`cached` rather than slipping back to invented numbers.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .cache import TTLCache
from .yfinance_client import ProviderUnavailable

logger = logging.getLogger(__name__)

IMF_URL = "https://www.imf.org/external/datamapper/api/v1/{code}"
COMTRADE_URL = "https://comtradeapi.un.org/public/v1/preview/C/A/HS"
TIMEOUT = 30.0

# The screen's universe. IMF keys countries by ISO3 and Comtrade by UN M49 code,
# and the trade matrix has to name all of them in a single request, so the list
# lives here rather than in the browser: one place, and the dropdown, the map
# bubbles and the treemap bands cannot disagree about who is where.
COUNTRIES: tuple[dict, ...] = (
    {"iso3": "USA", "m49": 842, "name": "United States", "region": "North America"},
    {"iso3": "CHN", "m49": 156, "name": "China", "region": "Asia"},
    {"iso3": "JPN", "m49": 392, "name": "Japan", "region": "Asia"},
    {"iso3": "DEU", "m49": 276, "name": "Germany", "region": "Europe"},
    {"iso3": "GBR", "m49": 826, "name": "United Kingdom", "region": "Europe"},
    {"iso3": "FRA", "m49": 251, "name": "France", "region": "Europe"},
    {"iso3": "IND", "m49": 699, "name": "India", "region": "Asia"},
    {"iso3": "BRA", "m49": 76, "name": "Brazil", "region": "South America"},
    {"iso3": "MEX", "m49": 484, "name": "Mexico", "region": "North America"},
    {"iso3": "CAN", "m49": 124, "name": "Canada", "region": "North America"},
    {"iso3": "AUS", "m49": 36, "name": "Australia", "region": "Oceania"},
    {"iso3": "RUS", "m49": 643, "name": "Russia", "region": "Europe"},
    {"iso3": "ZAF", "m49": 710, "name": "South Africa", "region": "Africa"},
    {"iso3": "NGA", "m49": 566, "name": "Nigeria", "region": "Africa"},
    {"iso3": "EGY", "m49": 818, "name": "Egypt", "region": "Africa"},
    {"iso3": "ARG", "m49": 32, "name": "Argentina", "region": "South America"},
    {"iso3": "TUR", "m49": 792, "name": "Türkiye", "region": "Europe"},
    {"iso3": "KOR", "m49": 410, "name": "South Korea", "region": "Asia"},
    {"iso3": "IDN", "m49": 360, "name": "Indonesia", "region": "Asia"},
    {"iso3": "SAU", "m49": 682, "name": "Saudi Arabia", "region": "Asia"},
)

# Screen indicator id -> (DataMapper code, unit, multiplier into that unit).
# The WEO quotes GDP in billions of dollars while the screen labels it "GDP
# (current US$)", so `gdp` carries the ×1e9 here rather than leaving a unit
# mismatch for the chart to hide.
INDICATORS: dict[str, tuple[str, str, float]] = {
    "gdp": ("NGDPD", "US$", 1e9),
    "gdp_per_capita": ("NGDPDPC", "US$", 1.0),
    "inflation": ("PCPIPCH", "%", 1.0),
    "unemployment": ("LUR", "%", 1.0),
    "debt_gdp": ("GGXWDG_NGDP", "%", 1.0),
    "current_account": ("BCA_NGDPD", "%", 1.0),
}

# A WEO vintage lands twice a year and Comtrade publishes an annual file, so a
# short window would only re-ask the same question. The degraded TTL is the
# opposite case: a failed fetch has to be retried soon, or one throttled minute
# pins the screen to the snapshot for the whole window.
LIVE_TTL = 12 * 3600.0
DEGRADED_TTL = 300.0

# 20 reporters × 19 partners is 380 rows — under the preview endpoint's 500-row
# cap. With more countries than that the list is split, pausing between
# requests because the preview rate-limits bursts.
REPORTER_CHUNK = 20
REPORTER_SLEEP = 1.5

_SNAPSHOT_PATH = (
    Path(os.environ["NEZA_CACHE_DIR"]) / "world_economy.json"
    if os.environ.get("NEZA_CACHE_DIR")
    else Path(__file__).resolve().parents[3] / ".cache" / "world_economy.json"
)

_cache: TTLCache[dict] = TTLCache(default_ttl=LIVE_TTL)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get_json(url: str, params: dict[str, str] | None = None) -> object:
    """GET and decode one JSON document; every failure is "no data"."""
    try:
        resp = httpx.get(url, params=params, timeout=TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:  # noqa: BLE001 — offline, 429 and 5xx mean the same here
        raise ProviderUnavailable(f"{url} failed: {exc}") from exc


def _snapshot(key: str) -> dict | None:
    """The last good payload for `key`, or None when there is nothing usable."""
    try:
        raw = json.loads(_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing or corrupt snapshot just means no cache
        return None
    doc = raw.get(key) if isinstance(raw, dict) else None
    return doc if isinstance(doc, dict) else None


def _remember(key: str, doc: dict) -> None:
    """Persist `key` next to the other snapshots, atomically."""
    try:
        try:
            raw = json.loads(_SNAPSHOT_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — nothing to merge into yet
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        raw[key] = doc
        _SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SNAPSHOT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        tmp.replace(_SNAPSHOT_PATH)
    except Exception:  # noqa: BLE001 — caching must never break a request
        logger.warning("could not persist world economy snapshot", exc_info=True)


def _serve(key: str, fetch: Callable[[], dict], label: str) -> dict:
    """Fresh cache hit, else a live fetch, else the last snapshot marked cached.

    Raises ProviderUnavailable when the feed is unreachable *and* nothing has
    ever been fetched — the screen would rather say there is no data than draw
    numbers nobody published.
    """
    hit = _cache.get(key)
    if hit is not None:
        return hit
    try:
        doc = fetch()
    except ProviderUnavailable as exc:
        logger.warning("%s unavailable: %s", label, exc)
        snap = _snapshot(key)
        if snap is None:
            raise
        doc = {**snap, "source": "cached"}
        _cache.set(key, doc, ttl=DEGRADED_TTL)
        return doc
    _remember(key, doc)
    _cache.set(key, doc, ttl=LIVE_TTL)
    return doc


def _parse_imf(code: str, raw: object, scale: float) -> dict[str, dict[str, float]]:
    """`{iso3: {year: value}}` for the screen's countries, junk dropped.

    DataMapper answers with every country on earth, and it writes a missing
    observation as `null` or `""`. Both mean "no data": the year is left out so
    the screen greys that bubble instead of plotting a zero that reads as a real
    measurement.
    """
    known = {c["iso3"] for c in COUNTRIES}
    values = raw.get("values", {}) if isinstance(raw, dict) else {}
    rows = values.get(code, {}) if isinstance(values, dict) else {}
    out: dict[str, dict[str, float]] = {}
    if not isinstance(rows, dict):
        return out
    for iso3, series in rows.items():
        if iso3 not in known or not isinstance(series, dict):
            continue
        points: dict[str, float] = {}
        for year, value in series.items():
            if value in (None, ""):
                continue
            try:
                points[str(year)] = round(float(value) * scale, 2)
            except (TypeError, ValueError):
                continue
        if points:
            out[iso3] = points
    return out


def _latest_year(values: dict[str, dict[str, float]]) -> int:
    """The last completed calendar year the WEO carries.

    DataMapper ships projections six years out, and a projected "GDP" drawn
    beside the actuals would be a forecast wearing a measurement's clothes, so
    anything at or after the current year is excluded.
    """
    current = datetime.now(timezone.utc).year
    years = [int(y) for series in values.values() for y in series if int(y) < current]
    return max(years) if years else current - 1


def indicators() -> dict:
    """Every indicator, every year, every country in one document.

    One request per indicator buys the whole 1980–2031 range at once, which is
    why the year slider, the indicator picker and the play animation need no
    further fetches.
    """

    def fetch() -> dict:
        series: dict[str, dict] = {}
        # Six independent documents. Asked one at a time the first paint of the
        # screen waited five seconds; in parallel it waits on the slowest only.
        with ThreadPoolExecutor(max_workers=len(INDICATORS)) as pool:
            pending = {
                name: pool.submit(_get_json, IMF_URL.format(code=code))
                for name, (code, _unit, _scale) in INDICATORS.items()
            }
            for name, (code, unit, scale) in INDICATORS.items():
                # `.result()` re-raises the ProviderUnavailable the fetch raised.
                rows = _parse_imf(code, pending[name].result(), scale)
                if not rows:
                    # A 200 with no usable rows is the same outage as a 500.
                    raise ProviderUnavailable(f"IMF WEO returned no usable rows for {code}")
                series[name] = {"unit": unit, "values": rows}
        return {
            "source": "imf-weo",
            "as_of": _now(),
            "latest_year": _latest_year(series["gdp"]["values"]),
            "countries": [
                {"iso3": c["iso3"], "name": c["name"], "region": c["region"]}
                for c in COUNTRIES
            ],
            "indicators": series,
        }

    return _serve("indicators", fetch, "IMF WEO")


def _parse_trade(rows: object) -> list[dict]:
    """`[{reporter, partner, value}]` from Comtrade rows, self-pairs dropped."""
    by_m49 = {c["m49"]: c["iso3"] for c in COUNTRIES}
    out: list[dict] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            reporter = by_m49.get(int(row["reporterCode"]))
            partner = by_m49.get(int(row["partnerCode"]))
            value = float(row["primaryValue"])
        except (KeyError, TypeError, ValueError):
            continue
        if reporter is None or partner is None or reporter == partner or value <= 0:
            continue
        out.append({"reporter": reporter, "partner": partner, "value": round(value, 2)})
    return out


def _trade_year(year: int) -> dict:
    """Goods exports reporter → partner for one year, in US dollars."""

    def fetch() -> dict:
        codes = [c["m49"] for c in COUNTRIES]
        partners = ",".join(str(c) for c in codes)
        flows: list[dict] = []
        for start in range(0, len(codes), REPORTER_CHUNK):
            chunk = codes[start : start + REPORTER_CHUNK]
            raw = _get_json(
                COMTRADE_URL,
                {
                    "reporterCode": ",".join(str(c) for c in chunk),
                    "partnerCode": partners,
                    "period": str(year),
                    "flowCode": "X",
                    "cmdCode": "TOTAL",
                },
            )
            rows = raw.get("data", []) if isinstance(raw, dict) else []
            flows.extend(_parse_trade(rows))
            if start + REPORTER_CHUNK < len(codes):
                time.sleep(REPORTER_SLEEP)
        flows.sort(key=lambda flow: flow["value"], reverse=True)
        return {"source": "un-comtrade", "as_of": _now(), "year": year, "flows": flows}

    return _serve(f"trade:{year}", fetch, f"UN Comtrade {year}")


def trade(year: int | None = None) -> dict:
    """Bilateral goods trade between the screen's countries for one year.

    Comtrade publishes a year months after it closes, so the caller may pass
    nothing and get the most recent year that actually has rows rather than an
    empty chart labelled with a year nobody reported.
    """
    if year is not None:
        return _trade_year(year)

    current = datetime.now(timezone.utc).year
    doc: dict = {"source": "un-comtrade", "as_of": _now(), "year": current - 1, "flows": []}
    for candidate in range(current - 1, current - 5, -1):
        doc = _trade_year(candidate)
        if doc["flows"]:
            break
    return doc
