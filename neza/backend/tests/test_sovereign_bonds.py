"""Sovereign bonds (Phase 15): list + detail over a mock DataProvider."""
from app.services.market_data.sovereign_bonds import (
    MockSovereignProvider,
    get_sovereign_provider,
)


def _provider() -> MockSovereignProvider:
    return MockSovereignProvider()


def test_list_returns_rows_and_summary() -> None:
    p = _provider()
    lst = p.list_sovereigns()

    assert lst.summary.count == len(lst.rows) == 19
    assert lst.summary.ig_count + lst.summary.hy_count == 19
    # Highest yield is the HY outlier; lowest is a core AAA.
    assert lst.summary.highest_10y is not None
    assert lst.summary.lowest_10y is not None
    assert lst.summary.highest_10y[1] > lst.summary.lowest_10y[1]
    assert lst.summary.widest_cds is not None


def test_detail_by_iso3_and_name() -> None:
    p = _provider()
    by_iso3 = p.detail("DEU")
    by_name = p.detail("germany")
    assert by_iso3 is not None
    assert by_name is not None
    assert by_iso3.country == by_name.country == "Germany"
    assert by_iso3.ratings and by_iso3.ratings[0].agency == "S&P"
    assert len(by_iso3.maturities) >= 9
    assert len(by_iso3.curve_snapshots) == 4
    assert len(by_iso3.history) > 700


def test_detail_unknown_returns_none() -> None:
    assert _provider().detail("ZZZ") is None


def test_ratings_and_cds_isolated() -> None:
    p = _provider()
    assert p.ratings("USA")[0].grade == "AA+"
    assert p.cds("TUR") == 320.0
    assert p.cds("ZZZ") is None


def test_singleton_returns_same_provider() -> None:
    assert get_sovereign_provider() is get_sovereign_provider()