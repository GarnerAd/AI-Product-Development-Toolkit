"""Exchange-calendar awareness for the status-bar session indicators.

Uses `pandas_market_calendars` to answer "is this market open right now". The
per-market calendar lookup is defensive: any unknown or failing calendar simply
reports the market as closed rather than raising.
"""
from __future__ import annotations

import datetime as dt
import math

from ...schemas.market import SessionCountdown, SessionState

# (code, label, candidate calendar names — first that resolves wins)
_MARKETS: list[tuple[str, str, list[str]]] = [
    ("NY", "New York", ["NYSE"]),
    ("LDN", "London", ["LSE"]),
    ("NSE", "India (NSE)", ["NSE"]),
    ("TYO", "Tokyo", ["JPX", "XJPX"]),
]


def _get_calendar(name: str):
    try:
        import pandas_market_calendars as mcal

        return mcal.get_calendar(name)
    except Exception:  # noqa: BLE001
        return None


def market_sessions(now: dt.datetime | None = None) -> list[SessionState]:
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)

    sessions: list[SessionState] = []
    for market, label, candidates in _MARKETS:
        calendar = None
        for name in candidates:
            calendar = _get_calendar(name)
            if calendar is not None:
                break
        is_open = False
        if calendar is not None:
            try:
                schedule = calendar.schedule(
                    start_date=(now - dt.timedelta(days=5)).date(),
                    end_date=now.date(),
                )
                for _, row in schedule.iterrows():
                    open_ts = row["market_open"].to_pydatetime()
                    close_ts = row["market_close"].to_pydatetime()
                    if open_ts.tzinfo is None:
                        open_ts = open_ts.replace(tzinfo=dt.timezone.utc)
                    if close_ts.tzinfo is None:
                        close_ts = close_ts.replace(tzinfo=dt.timezone.utc)
                    if open_ts <= now <= close_ts:
                        is_open = True
                        break
            except Exception:  # noqa: BLE001
                is_open = False
        sessions.append(SessionState(market=market, label=label, is_open=is_open))
    return sessions


def us_market_open(now: dt.datetime | None = None) -> bool:
    """True when the NYSE session is open.

    Fails closed: if the calendar cannot be resolved the market is reported as
    closed, so the risk gate never approves a trade on an unknown session.
    """
    for session in market_sessions(now):
        if session.market == "NY":
            return session.is_open
    return False


def _fmt_span(minutes: int, open_now: bool) -> str:
    h, m = minutes // 60, minutes % 60
    return f"{h}h{m:02d} left" if open_now else f"in {h}h{m:02d}"


def session_countdowns(now: dt.datetime | None = None) -> list[SessionCountdown]:
    """Per-market clock: "5h56 left" while open, "in 12h41" while closed."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)

    countdowns: list[SessionCountdown] = []
    for market, label, candidates in _MARKETS:
        calendar = None
        for name in candidates:
            calendar = _get_calendar(name)
            if calendar is not None:
                break
        if calendar is None:
            countdowns.append(SessionCountdown(market=market, label=label, is_open=False, text="—"))
            continue

        try:
            schedule = calendar.schedule(
                start_date=(now - dt.timedelta(days=5)).date(),
                end_date=(now + dt.timedelta(days=8)).date(),
            )
            sessions: list[tuple[dt.datetime, dt.datetime]] = []
            for _, row in schedule.iterrows():
                open_ts = row["market_open"].to_pydatetime()
                close_ts = row["market_close"].to_pydatetime()
                if open_ts.tzinfo is None:
                    open_ts = open_ts.replace(tzinfo=dt.timezone.utc)
                if close_ts.tzinfo is None:
                    close_ts = close_ts.replace(tzinfo=dt.timezone.utc)
                sessions.append((open_ts, close_ts))

            countdown = None
            for open_ts, close_ts in sessions:
                if open_ts <= now <= close_ts:
                    minutes = math.ceil((close_ts - now).total_seconds() / 60)
                    countdown = SessionCountdown(market=market, label=label, is_open=True, text=_fmt_span(minutes, True))
                    break
            if countdown is None:
                for open_ts, _close_ts in sessions:
                    if open_ts > now:
                        minutes = math.ceil((open_ts - now).total_seconds() / 60)
                        countdown = SessionCountdown(market=market, label=label, is_open=False, text=_fmt_span(minutes, False))
                        break
            if countdown is None:
                countdown = SessionCountdown(market=market, label=label, is_open=False, text="—")
        except Exception:  # noqa: BLE001 — a failing calendar reports closed, never raises
            countdown = SessionCountdown(market=market, label=label, is_open=False, text="—")

        countdowns.append(countdown)
    return countdowns