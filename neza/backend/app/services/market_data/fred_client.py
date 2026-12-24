"""FRED (Federal Reserve Economic Data) client.

Feeds the Sovereign / Macro tabs. Requires `FRED_API_KEY`; without it the
provider reports series as unavailable rather than inventing macro numbers.
"""
from __future__ import annotations

import httpx
import pandas as pd

from .yfinance_client import ProviderUnavailable

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"


class FredClient:
    def __init__(self, api_key: str = "") -> None:
        self.api_key = (api_key or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def series(self, series_id: str, limit: int = 520) -> pd.Series:
        """Return an ascending date-indexed Series of values for a FRED series."""
        if not self.enabled:
            raise ProviderUnavailable("FRED_API_KEY is not set")

        try:
            resp = httpx.get(
                FRED_OBSERVATIONS_URL,
                params={
                    "series_id": series_id,
                    "api_key": self.api_key,
                    "file_type": "json",
                    "sort_order": "desc",
                    "limit": limit,
                },
                timeout=15.0,
            )
            resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(f"FRED request failed: {exc}") from exc

        dates: list[pd.Timestamp] = []
        values: list[float] = []
        for obs in resp.json().get("observations", []) or []:
            raw = obs.get("value")
            if raw in (None, "."):
                continue
            try:
                values.append(float(raw))
            except (TypeError, ValueError):
                continue
            dates.append(pd.Timestamp(obs["date"]))

        if not values:
            raise ProviderUnavailable(f"FRED series {series_id} is empty")
        return pd.Series(values, index=dates).sort_index()