"""yfinance client wrapper.

Normalises yfinance's return shapes into `{ticker: DataFrame}` and enforces a
hard wall-clock timeout via a worker thread, because yfinance's own request
timeouts are not reliably applied to every internal call. Any failure raises
`ProviderUnavailable` so the provider falls back cleanly and quickly.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pandas as pd
import yfinance as yf

# Substrings that mark a transient, retryable provider throttle.
_RATE_LIMIT_HINTS = ("too many requests", "ratelimit", "rate limit", "429")

# Chunks bound the blast radius of a failed request. With threaded downloads a
# 30-ticker chunk completes in ~1-2s, so this costs almost nothing.
_BATCH_SIZE = 30

# Overall budget for one multi-chunk download, so a throttled provider cannot
# make a single request hang for minutes.
_DEADLINE_SECONDS = 20.0


class ProviderUnavailable(Exception):
    """Raised when a provider cannot return usable data (offline, no key, rate limit)."""


class YfClient:
    def __init__(self, timeout: float = 12.0) -> None:
        self.timeout = timeout

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        text = f"{type(exc).__name__} {exc}".lower()
        return any(hint in text for hint in _RATE_LIMIT_HINTS)

    def _download_with_retry(
        self, tickers: list[str], period: str, interval: str, retries: int
    ):
        """Run the download with a hard timeout and a short backoff on 429s.

        Yahoo throttles bursts; a couple of spaced retries recovers most of them
        where a single attempt would silently drop the whole batch to synthetic
        data. Timeouts are not retried — a hung request will hang again.
        """
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(self._download, tickers, period, interval)
            try:
                return future.result(timeout=self.timeout)
            except FutureTimeout as exc:
                future.cancel()
                raise ProviderUnavailable(f"yfinance timed out after {self.timeout}s") from exc
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < retries and self._is_rate_limit(exc):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise ProviderUnavailable(f"yfinance download failed: {exc}") from exc
            finally:
                # Do not wait for a possibly-hung worker thread.
                executor.shutdown(wait=False)
        raise ProviderUnavailable(f"yfinance download failed: {last_error}")

    def _download(self, tickers: list[str], period: str, interval: str):
        return yf.download(
            tickers,
            period=period,
            interval=interval,
            group_by="ticker",
            auto_adjust=True,
            progress=False,
            # yfinance fetches tickers sequentially when threads=False: 51
            # tickers took ~20s and blew the timeout, versus ~2s threaded.
            threads=True,
            timeout=15,
        )

    def history(
        self,
        tickers: list[str],
        period: str = "1y",
        interval: str = "1d",
        retries: int = 2,
    ) -> dict[str, pd.DataFrame]:
        """Download daily history for several tickers, keyed by ticker."""
        if not tickers:
            return {}

        merged: dict[str, pd.DataFrame] = {}
        errors: list[str] = []
        started = time.monotonic()
        for start in range(0, len(tickers), _BATCH_SIZE):
            chunk = tickers[start : start + _BATCH_SIZE]
            try:
                merged.update(self._history_chunk(chunk, period, interval, retries))
            except ProviderUnavailable as exc:
                errors.append(str(exc))
            # Bound total latency: on a throttled connection every chunk can
            # burn the full timeout, so stop once the budget is spent.
            if time.monotonic() - started >= _DEADLINE_SECONDS:
                errors.append("deadline reached")
                break

        if not merged:
            raise ProviderUnavailable("; ".join(errors) or "yfinance returned no usable series")
        return merged

    def _history_chunk(
        self,
        tickers: list[str],
        period: str,
        interval: str,
        retries: int,
    ) -> dict[str, pd.DataFrame]:
        data = self._download_with_retry(tickers, period, interval, retries)

        if data is None or data.empty:
            raise ProviderUnavailable("yfinance returned no data")

        result: dict[str, pd.DataFrame] = {}
        if isinstance(data.columns, pd.MultiIndex):
            for t in tickers:
                if t in data.columns.get_level_values(0):
                    df = data[t].dropna(how="all")
                    if not df.empty:
                        result[t] = df
        elif len(tickers) == 1:
            df = data.dropna(how="all")
            if not df.empty:
                result[tickers[0]] = df

        if not result:
            raise ProviderUnavailable("yfinance returned no usable series")
        return result

    def closes(
        self,
        tickers: list[str],
        period: str = "1y",
        interval: str = "1d",
    ) -> dict[str, pd.Series]:
        """Return `{ticker: close Series}` for the requested tickers."""
        history = self.history(tickers, period=period, interval=interval)
        return {t: df["Close"] for t, df in history.items() if "Close" in df}