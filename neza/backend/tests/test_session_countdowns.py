"""Status-bar session clocks: every market reports an honest countdown string."""
from app.services.market_data.calendar import session_countdowns


def test_session_countdowns_cover_all_markets() -> None:
    countdowns = session_countdowns()

    assert {c.market for c in countdowns} >= {"NY", "LDN", "NSE", "TYO"}
    for c in countdowns:
        # Resolved to a real string of the form "5h56 left" / "in 12h41", or "—"
        # only when the calendar fails — never an empty or missing field.
        assert isinstance(c.text, str) and c.text
        assert isinstance(c.is_open, bool)


def test_session_countdowns_are_deterministic_for_a_fixed_now() -> None:
    import datetime as dt

    now = dt.datetime(2026, 3, 3, 15, 30, tzinfo=dt.timezone.utc)  # a Tuesday
    a = session_countdowns(now)
    b = session_countdowns(now)

    assert [(c.market, c.text) for c in a] == [(c.market, c.text) for c in b]