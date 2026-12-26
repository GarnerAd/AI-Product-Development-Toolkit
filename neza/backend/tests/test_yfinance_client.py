"""The Yahoo batch: small paced chunks, one retry, then a cool-down for the IP.

The dashboard sat on a cached snapshot for half a day because a 30-ticker
threaded chunk earned 429s that were retried twice, twice per cycle, every
fifteen minutes. These tests pin the three things that stop it: chunks of ten,
a single paced retry, and a cool-down every yfinance caller in the process
honours (see `yahoo_throttle`).
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pandas as pd
import pytest

from app.services.market_data import yfinance_client, yahoo_throttle
from app.services.market_data.yfinance_client import ProviderUnavailable, YfClient


class YFRateLimitError(Exception):
    """yfinance's own 429; matched on the class name."""


@pytest.fixture(autouse=True)
def _fresh_gate():
    yahoo_throttle.reset()
    yield
    yahoo_throttle.reset()


def _frame() -> pd.DataFrame:
    index = pd.bdate_range("2026-01-01", periods=3)
    return pd.DataFrame({"Close": [100.0, 101.0, 102.0]}, index=index)


def _multi_frame(tickers: list[str]) -> pd.DataFrame:
    """The `group_by="ticker"` shape `yf.download` returns for a batch."""
    index = pd.bdate_range("2026-01-01", periods=3)
    columns = pd.MultiIndex.from_product([tickers, ["Close", "Open"]], names=["Ticker", "Price"])
    return pd.DataFrame(100.0, index=index, columns=columns)


def _record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the pacing instead of waiting for it."""
    slept: list[float] = []
    monkeypatch.setattr(
        yfinance_client,
        "time",
        SimpleNamespace(sleep=slept.append, monotonic=time.monotonic),
    )
    return slept


def test_history_fetches_small_paced_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    client = YfClient()
    seen: list[list[str]] = []

    def chunk(tickers, period, interval, retries):
        seen.append(list(tickers))
        return {t: _frame() for t in tickers}

    monkeypatch.setattr(client, "_history_chunk", chunk)
    slept = _record_sleeps(monkeypatch)

    out = client.history([f"S{i}" for i in range(25)])

    assert yfinance_client._BATCH_SIZE <= 10
    assert [len(c) for c in seen] == [10, 10, 5]
    assert len(out) == 25
    # Paced between chunks, never before the first: the single-chunk calls
    # (ticker chips, the curve) must not pay for this.
    assert len(slept) == 2


def test_a_rate_limit_is_retried_once_then_cools_down(monkeypatch: pytest.MonkeyPatch) -> None:
    client = YfClient()
    attempts: list[int] = []

    def download(tickers, period, interval):
        attempts.append(1)
        raise YFRateLimitError("Too Many Requests. Rate limited. Try after a while.")

    monkeypatch.setattr(client, "_download", download)
    slept = _record_sleeps(monkeypatch)

    with pytest.raises(ProviderUnavailable, match="download failed"):
        client.history(["AAPL"])

    assert len(attempts) == 2, "one attempt plus a single paced retry"
    assert slept == [yfinance_client._RETRY_PACE]
    assert yahoo_throttle.in_cooldown(), "a second 429 must stop all yfinance traffic"


def test_the_cooldown_skips_the_network_for_every_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once Yahoo has refused the IP, a caller gets the snapshot, not a 429."""
    client = YfClient()
    calls: list[int] = []

    def download(tickers, period, interval):
        calls.append(1)
        return None

    monkeypatch.setattr(client, "_download", download)
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))

    with pytest.raises(ProviderUnavailable, match="cooling down"):
        client.history(["AAPL"])

    assert calls == []


def test_a_429_on_a_later_chunk_keeps_what_was_already_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = YfClient()
    seen: list[int] = []

    def chunk(tickers, period, interval, retries):
        seen.append(len(tickers))
        if len(seen) == 2:
            yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
            raise ProviderUnavailable("yfinance download failed: 429")
        return {t: _frame() for t in tickers}

    monkeypatch.setattr(client, "_history_chunk", chunk)
    _record_sleeps(monkeypatch)

    out = client.history([f"S{i}" for i in range(30)])

    assert len(out) == 10, "the chunk that succeeded is real data, keep it"
    assert len(seen) == 2, "the remaining chunks would only extend the cool-down"


def test_the_429_yf_download_swallows_is_read_back_from_shared_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`yf.download` never raises: the refusal lands in `yfinance.shared._ERRORS`."""
    client = YfClient()
    monkeypatch.setattr(yfinance_client.yf, "download", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(
        yfinance_client.yf.shared,
        "_ERRORS",
        {"AAPL": "YFRateLimitError('Too Many Requests. Rate limited. Try after a while.')"},
    )
    slept = _record_sleeps(monkeypatch)

    with pytest.raises(ProviderUnavailable, match="YFRateLimitError"):
        client.history(["AAPL"])

    assert len(slept) == 1, "the swallowed 429 gets the same single paced retry"
    assert yahoo_throttle.in_cooldown()
    # The research tab names the exception in its note; the batch path must
    # not downgrade that to some private wrapper's name.
    assert type(yahoo_throttle.last_error()).__name__ == "YFRateLimitError"


def test_a_partial_chunk_keeps_its_data_and_still_cools_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = YfClient()
    monkeypatch.setattr(
        yfinance_client.yf, "download", lambda *a, **k: _multi_frame(["AAPL"])
    )
    monkeypatch.setattr(
        yfinance_client.yf.shared, "_ERRORS", {"MSFT": "YFRateLimitError('429')"}
    )
    _record_sleeps(monkeypatch)

    out = client.history(["AAPL", "MSFT"])

    assert list(out) == ["AAPL"]
    assert yahoo_throttle.in_cooldown()


def test_a_hung_download_is_not_retried_and_is_not_a_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = YfClient(timeout=0.05)
    calls: list[int] = []

    def download(tickers, period, interval):
        calls.append(1)
        time.sleep(1.0)
        return None

    monkeypatch.setattr(client, "_download", download)

    with pytest.raises(ProviderUnavailable, match="timed out"):
        client.history(["AAPL"])

    assert len(calls) == 1
    assert not yahoo_throttle.in_cooldown()


def test_is_rate_limit_reads_the_error_name_and_the_message() -> None:
    assert yahoo_throttle.is_rate_limit(YFRateLimitError("nope"))
    assert yahoo_throttle.is_rate_limit(RuntimeError("HTTP 429: Too Many Requests"))
    assert not yahoo_throttle.is_rate_limit(ConnectionError("connection refused"))


def _summary_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == yfinance_client.__name__]


def test_a_clean_batch_logs_one_summary_line_at_info(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One line per cycle, so a healthy tick is quiet and a bad one is readable."""
    client = YfClient()
    monkeypatch.setattr(
        client,
        "_history_chunk",
        lambda tickers, period, interval, retries: {t: _frame() for t in tickers},
    )
    _record_sleeps(monkeypatch)

    with caplog.at_level("INFO", logger=yfinance_client.__name__):
        client.history([f"S{i}" for i in range(12)])

    assert _summary_lines(caplog) == [
        "yahoo: 2/2 chunk(s) sent for 12 ticker(s), 0 rate-limited, cooldown off"
    ]
    assert caplog.records[-1].levelname == "INFO"


def test_each_window_that_ends_in_a_refusal_doubles_the_next_one() -> None:
    """A flat window is re-armed by the knock at its end, so it has to grow."""
    waits: list[float] = []
    for _ in range(6):
        yahoo_throttle._cooldown_until = 0.0  # the previous window ran out
        yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
        waits.append(yahoo_throttle.remaining())

    base = yahoo_throttle.COOLDOWN_SECONDS
    assert waits[:4] == [pytest.approx(base * 2**n, abs=1.0) for n in range(4)]
    assert waits[-1] == pytest.approx(yahoo_throttle.MAX_COOLDOWN_SECONDS, abs=1.0)
    assert waits == sorted(waits), "the wait only grows until it caps"


def test_a_burst_inside_one_window_escalates_it_once() -> None:
    """Three callers refused in the same second are one episode, not three."""
    for _ in range(3):
        yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))

    assert yahoo_throttle.remaining() == pytest.approx(yahoo_throttle.COOLDOWN_SECONDS, abs=1.0)

    yahoo_throttle._cooldown_until = 0.0
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    assert yahoo_throttle.remaining() == pytest.approx(
        2 * yahoo_throttle.COOLDOWN_SECONDS, abs=1.0
    )


def test_a_success_puts_the_escalation_back_at_the_base_window() -> None:
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    assert yahoo_throttle.in_cooldown()
    assert not yahoo_throttle.needs_probe(), "nothing is sent while the gate is shut"

    # The cool-down runs out: the IP has been quiet, so the next call probes.
    yahoo_throttle._cooldown_until = 0.0
    assert yahoo_throttle.needs_probe()

    yahoo_throttle.record_success()
    assert not yahoo_throttle.needs_probe()

    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    assert yahoo_throttle.remaining() == pytest.approx(yahoo_throttle.COOLDOWN_SECONDS, abs=1.0)


def test_the_first_call_after_a_refusal_is_a_single_ticker_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery leads with one request, not the ten a full chunk sends at once."""
    client = YfClient()
    seen: list[list[str]] = []

    def chunk(tickers, period, interval, retries):
        seen.append(list(tickers))
        return {t: _frame() for t in tickers}

    monkeypatch.setattr(client, "_history_chunk", chunk)
    _record_sleeps(monkeypatch)
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    yahoo_throttle._cooldown_until = 0.0  # the window ran out

    client.history([f"S{i}" for i in range(25)])

    assert [len(c) for c in seen] == [1, 10, 10, 4]
    assert not yahoo_throttle.needs_probe(), "the probe was answered, so the batch is back to normal"


def test_a_clean_batch_ends_the_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    client = YfClient()
    monkeypatch.setattr(
        client,
        "_history_chunk",
        lambda tickers, period, interval, retries: {t: _frame() for t in tickers},
    )
    _record_sleeps(monkeypatch)
    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    yahoo_throttle._cooldown_until = 0.0

    client.history(["AAPL"])

    yahoo_throttle.mark_rate_limited(YFRateLimitError("429"))
    assert yahoo_throttle.remaining() == pytest.approx(yahoo_throttle.COOLDOWN_SECONDS, abs=1.0)


def test_a_throttled_batch_logs_the_cool_down_once_at_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The throttled cycle warns with the cool-down, and the next one says it
    sent nothing — instead of a "Failed downloads" block per ticker."""
    client = YfClient()
    monkeypatch.setattr(
        client, "_history_chunk", lambda tickers, period, interval, retries: {}
    )
    _record_sleeps(monkeypatch)
    yahoo_throttle.mark_rate_limited(YFRateLimitError("Too Many Requests"))

    with caplog.at_level("INFO", logger=yfinance_client.__name__):
        with pytest.raises(ProviderUnavailable):
            client.history(["AAPL"])
        with pytest.raises(ProviderUnavailable):
            client.history([f"S{i}" for i in range(25)])

    lines = _summary_lines(caplog)
    assert lines[0].startswith(
        "yahoo: 0/1 chunk(s) sent for 1 ticker(s), 0 rate-limited, cooldown "
    )
    assert lines[1].startswith(
        "yahoo: 0/3 chunk(s) sent for 25 ticker(s), 0 rate-limited, cooldown "
    ), "nothing went out while the gate was open"
    assert lines[0].endswith("s left") and lines[1].endswith("s left")
    assert len(lines) == 2, "one summary line per cycle, and none per ticker"
    assert all(r.levelname == "WARNING" for r in caplog.records)

