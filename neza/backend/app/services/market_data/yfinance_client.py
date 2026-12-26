"""yfinance client wrapper.

Normalises yfinance's return shapes into `{ticker: DataFrame}` and enforces a
hard wall-clock timeout via a worker thread, because yfinance's own request
timeouts are not reliably applied to every internal call. Any failure raises
`ProviderUnavailable` so the provider falls back cleanly and quickly.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pandas as pd
import yfinance as yf

from . import yahoo_throttle

logger = logging.getLogger(__name__)

# Chunks bound the blast radius of a failed request *and* the burst the limiter
# sees. A 30-ticker threaded chunk is 30 simultaneous HTTP requests from one IP,
# which is what earned the 429s that left the overview on a cached snapshot for
# half a day; the same 51 tickers fetched in tens take ~5s and stay under it.
_BATCH_SIZE = 10

# Pause between chunks so a multi-chunk batch arrives as a trickle rather than
# as back-to-back bursts. Nothing is paid for the first chunk, which is the only
# one the ticker-chips and curve calls ever need.
_CHUNK_PAUSE = 1.5

# One paced retry: a lone 429 is often a blip, but a second one means the
# limiter has the IP and only waiting helps — that is `yahoo_throttle`'s job.
_RETRY_PACE = 2.0

# Overall budget for one multi-chunk download (the 51-symbol overview is six
# paced chunks), so a throttled provider cannot make a request hang for minutes.
_DEADLINE_SECONDS = 40.0

# `yf.download` keeps its per-ticker frames and errors in module-level dicts
# (`yfinance.shared`), so two downloads in one process overwrite each other.
# One at a time: the overview batch and the ticker-chips must not race, and
# serialising them also keeps two bursts from hitting Yahoo at once.
_DOWNLOAD_LOCK = threading.Lock()


class ProviderUnavailable(Exception):
    """Raised when a provider cannot return usable data (offline, no key, rate limit)."""


class YFRateLimitError(yf.exceptions.YFRateLimitError):
    """Yahoo refused the request, surfaced by the batch download.

    `yf.download` never raises — it swallows the 429 per ticker and leaves only
    the repr behind in `yfinance.shared._ERRORS`. This re-raises it as the very
    class the single-ticker path raises (and takes the message yfinance's own
    does not), so logs and the research note keep naming YFRateLimitError.
    """

    def __init__(self, description: str = "") -> None:
        Exception.__init__(self, description)


class YfClient:
    def __init__(self, timeout: float = 12.0) -> None:
        self.timeout = timeout

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        return yahoo_throttle.is_rate_limit(exc)

    def _download_with_retry(
        self, tickers: list[str], period: str, interval: str, retries: int
    ):
        """Run the download with a hard timeout and at most one paced retry.

        Two 429s in a row mean the limiter has the IP, so rather than retrying
        until the batch succeeds the cool-down is set: the caller falls back to
        its snapshot and every other yfinance caller in the process waits too.
        Timeouts are not retried — a hung request will hang again.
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
                if self._is_rate_limit(exc):
                    if attempt < retries:
                        time.sleep(_RETRY_PACE * (attempt + 1))
                        continue
                    yahoo_throttle.mark_rate_limited(exc)
                raise ProviderUnavailable(f"yfinance download failed: {exc}") from exc
            finally:
                # Do not wait for a possibly-hung worker thread.
                executor.shutdown(wait=False)
        raise ProviderUnavailable(f"yfinance download failed: {last_error}")

    def _download(self, tickers: list[str], period: str, interval: str):
        with _DOWNLOAD_LOCK:
            data = yf.download(
                tickers,
                period=period,
                interval=interval,
                group_by="ticker",
                auto_adjust=True,
                progress=False,
                # yfinance fetches tickers sequentially when threads=False: 51
                # tickers took ~20s and blew the timeout, versus ~2s threaded.
                # The concurrency limit lives in _BATCH_SIZE instead.
                threads=True,
                timeout=15,
            )
            errors = list(yf.shared._ERRORS.values())

        # `download` never raises: a refused ticker comes back as an empty frame
        # plus a logged "Failed downloads" line. Reading the errors back is what
        # lets the retry and the cool-down see a 429 at all — without it a
        # throttled batch is just "no data", retried at the next cycle forever.
        throttled = [error for error in errors if yahoo_throttle.is_rate_limit(error)]
        if not throttled:
            return data
        detail = "; ".join(sorted(set(throttled))[:3])
        if data is None or data.empty:
            raise YFRateLimitError(detail)
        # Some of the chunk arrived, but Yahoo is refusing the IP: let the
        # cool-down stop the remaining chunks rather than earning more 429s.
        yahoo_throttle.mark_rate_limited(YFRateLimitError(detail))
        return data

    def history(
        self,
        tickers: list[str],
        period: str = "1y",
        interval: str = "1d",
        retries: int = 1,
    ) -> dict[str, pd.DataFrame]:
        """Download daily history for several tickers, keyed by ticker."""
        if not tickers:
            return {}

        waiting = yahoo_throttle.remaining()
        if waiting > 0:
            # Yahoo already refused this IP in the window; the caller's snapshot
            # is better than another 429 that would extend the cool-down.
            self._log_cycle(tickers, sent=0, throttled=0, total=len(self._batches(tickers, False)))
            raise ProviderUnavailable(
                f"yfinance cooling down after a Yahoo rate limit ({waiting:.0f}s left)"
            )

        batches = self._batches(tickers, yahoo_throttle.needs_probe())
        merged: dict[str, pd.DataFrame] = {}
        errors: list[str] = []
        started = time.monotonic()
        sent = 0
        throttled = 0
        for index, chunk in enumerate(batches):
            if index:
                time.sleep(_CHUNK_PAUSE)
            sent += 1
            try:
                merged.update(self._history_chunk(chunk, period, interval, retries))
            except ProviderUnavailable as exc:
                errors.append(str(exc))
            if yahoo_throttle.in_cooldown():
                # The limiter has the IP: the remaining chunks would 429 too,
                # and every attempt pushes the cool-down out again.
                throttled += 1
                break
            # Bound total latency: on a throttled connection every chunk can
            # burn the full timeout, so stop once the budget is spent.
            if time.monotonic() - started >= _DEADLINE_SECONDS:
                errors.append("deadline reached")
                break

        self._log_cycle(tickers, sent=sent, throttled=throttled, total=len(batches))
        if not merged:
            raise ProviderUnavailable("; ".join(errors) or "yfinance returned no usable series")
        # Real rows came back and nothing refused them: Yahoo is answering, so
        # the gate stops escalating. Ignored while a cool-down is open, which is
        # what a partly-refused batch leaves behind.
        yahoo_throttle.record_success()
        return merged

    @staticmethod
    def _batches(tickers: list[str], probe: bool) -> list[list[str]]:
        """Split a request into chunks; recovering from a refusal, lead with one.

        A single ticker is a single HTTP request whatever `threads` says, where a
        full chunk is ten at once — and a burst is what renews a penalty rather
        than lifting it. Only the first chunk is a probe; the rest of the batch
        is asked for as usual.
        """
        if not tickers:
            return []
        first = 1 if probe and len(tickers) > 1 else _BATCH_SIZE
        return [tickers[:first]] + [
            tickers[start : start + _BATCH_SIZE] for start in range(first, len(tickers), _BATCH_SIZE)
        ]

    @staticmethod
    def _log_cycle(tickers: list[str], sent: int, throttled: int, total: int) -> None:
        """One summary line per batch — what was asked of Yahoo and what it cost.

        A throttled cycle warns: that is the line an operator needs, and it
        replaces the per-ticker "Failed downloads" wall. A clean cycle is info,
        so an ordinary fifteen-minute tick adds nothing to the log.
        """
        left = yahoo_throttle.remaining()
        text = "yahoo: %d/%d chunk(s) sent for %d ticker(s), %d rate-limited, cooldown %s"
        args = (
            sent,
            total,
            len(tickers),
            throttled,
            f"{left:.0f}s left" if left > 0 else "off",
        )
        if throttled or left > 0:
            logger.warning(text, *args)
        else:
            logger.info(text, *args)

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