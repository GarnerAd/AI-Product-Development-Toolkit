"""Sovereign bonds: list + detail, backed by a pluggable DataProvider.

Ratings and CDS have no good free API, so the provider interface is split in a
way that a paid feed (e.g. S&P / Moody's / Markit) can drop in behind the same
`SovereignDataProvider` boundary. For now `MockSovereignProvider` serves
deterministic, clearly-labelled static data so the UI is fully wired. Stale or
missing fields are flagged in the payload rather than guessed.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta, timezone

from ...schemas.market import (
    CurveSnapshot,
    MaturityRow,
    Rating,
    SovereignDetail,
    SovereignList,
    SovereignListSummary,
    SovereignRow,
    YieldPoint,
)

# (country, iso3, S&P, Moody's, Fitch, 10Y %, 2Y %, policy %, CPI %, CDS bps)
# Ratings use the agency's own symbols; None = no reliable public feed.
_MOCK: list[tuple[str, str, str | None, str | None, str | None, float, float, float, float, float]] = [
    ("United States", "USA", "AA+", "Aaa", "AA+", 4.35, 4.55, 5.25, 2.9, 20),
    ("Germany", "DEU", "AAA", "Aaa", "AAA", 2.30, 2.28, 3.65, 2.2, 5),
    ("Japan", "JPN", "A+", "A1", "A", 0.92, 0.65, -0.10, 2.8, 15),
    ("United Kingdom", "GBR", "AA", "Aa3", "AA-", 4.50, 4.60, 4.75, 3.0, 25),
    ("France", "FRA", "AA-", "Aa3", "AA-", 3.02, 2.98, 3.65, 2.4, 10),
    ("Italy", "ITA", "BBB", "Baa3", "BBB", 3.58, 3.45, 3.65, 2.6, 60),
    ("Spain", "ESP", "A", "Baa1", "A-", 3.12, 3.02, 3.65, 2.8, 55),
    ("Canada", "CAN", "AAA", "Aaa", "AA+", 3.30, 3.55, 4.25, 2.7, 18),
    ("Australia", "AUS", "AAA", "Aaa", "AAA", 4.10, 4.05, 3.60, 3.5, 12),
    ("Switzerland", "CHE", "AAA", "Aaa", "AAA", 0.68, 0.55, 1.50, 1.2, 4),
    ("South Korea", "KOR", "AA", "Aa2", "AA-", 3.42, 3.38, 3.50, 2.1, 40),
    ("China", "CHN", "A+", "A1", "A+", 2.38, 2.30, 1.90, 0.9, 45),
    ("India", "IND", "BBB-", "Baa3", "BBB-", 7.12, 6.98, 6.50, 5.4, 70),
    ("Brazil", "BRA", "BB-", "Ba2", "BB", 11.45, 11.90, 12.25, 4.5, 160),
    ("Mexico", "MEX", "BBB", "Baa2", "BBB-", 9.52, 9.80, 9.50, 4.8, 110),
    ("Indonesia", "IDN", "BBB", "Baa2", "BBB", 6.82, 6.70, 6.00, 3.2, 85),
    ("Saudi Arabia", "SAU", "A", "A1", "A", 5.20, 5.35, 5.25, 2.5, 50),
    ("South Africa", "ZAF", "BB-", "Ba2", "BB-", 10.55, 10.90, 8.75, 5.0, 220),
    ("Turkey", "TUR", "B", "B3", "B+", 25.40, 26.10, 50.00, 65.0, 320),
]


def _is_ig(sp: str | None) -> bool:
    """IG if the S&P grade is BBB- or better (a mock ledger stands in for a rating feed)."""
    if sp is None:
        return False
    order = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-"]
    return sp in order


def _real_rate(y10: float, cpi: float) -> float:
    return round(y10 - cpi, 2)


def _inverted(y10: float, y2: float) -> bool:
    return (y10 - y2) < -0.01


def _as_of() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve(country: str) -> tuple[str, str, str | None, str | None, str | None, float, float, float, float, float] | None:
    """Match a row by ISO3 or full name (case-insensitive)."""
    key = country.strip().lower()
    for row in _MOCK:
        if row[1].lower() == key or row[0].lower() == key:
            return row
    return None
def _tenor_levels(y10: float, y2: float) -> dict[str, float]:
    """Synthesise a full 3M–30Y curve from the 10Y/2Y anchors."""
    return {
        "3M": round(y2 * 0.90, 3),
        "1Y": round(y2 * 0.95, 3),
        "2Y": round(y2, 3),
        "3Y": round((y2 + y10) / 2 - 0.05, 3),
        "5Y": round((y2 + y10) / 2, 3),
        "7Y": round(y10 - 0.06, 3),
        "10Y": round(y10, 3),
        "20Y": round(y10 + 0.12, 3),
        "30Y": round(y10 + 0.20, 3),
    }


def _history(anchor: float, days: int = 700) -> list[YieldPoint]:
    """Deterministic daily 10Y history around the current anchor."""
    out: list[YieldPoint] = []
    today = date.today()
    for i in range(days, -1, -1):
        d = today - timedelta(days=i)
        noise = i * 7919  # deterministic pseudo-random
        wave = ((noise % 73) - 36) / 100.0 + (i % 11) * 0.004
        y = max(0.01, anchor + wave)
        out.append(YieldPoint(tenor="10Y", yield_pct=round(y, 3), source="mock", as_of=d.isoformat()))
    return out


class SovereignDataProvider(ABC):
    """Interface a live vendor feed implements to back the screen.

    `list_sovereigns()` drives the list view; `detail()` drives the drill-in.
    Ratings and CDS are isolated because they have no free source — a paid
    Markit/S&P feed can implement `ratings()` / `cds()` without touching the
    yield logic.
    """

    @abstractmethod
    def list_sovereigns(self) -> SovereignList: ...

    @abstractmethod
    def detail(self, country: str) -> SovereignDetail | None: ...

    @abstractmethod
    def ratings(self, country: str) -> list[Rating]: ...

    @abstractmethod
    def cds(self, country: str) -> float | None: ...
class MockSovereignProvider(SovereignDataProvider):
    """Static, deterministic data so the UI works before a paid feed is wired."""

    def ratings(self, country: str) -> list[Rating]:
        row = _resolve(country)
        if row is None:
            return []
        return [
            Rating(agency="S&P", grade=row[2]),
            Rating(agency="Moody's", grade=row[3]),
            Rating(agency="Fitch", grade=row[4]),
        ]

    def cds(self, country: str) -> float | None:
        row = _resolve(country)
        return row[9] if row is not None else None

    def list_sovereigns(self) -> SovereignList:
        rows: list[SovereignRow] = []
        for (country, iso3, sp, m, f, y10, y2, pol, cpi, cds) in _MOCK:
            ig = _is_ig(sp)
            rows.append(
                SovereignRow(
                    country=country,
                    iso3=iso3,
                    sp=sp,
                    moodys=m,
                    fitch=f,
                    yield_10y=y10,
                    yield_2y=y2,
                    policy_rate=pol,
                    real_rate=_real_rate(y10, cpi),
                    spread_vs_us_bp=round((y10 - 4.35) * 100, 1),
                    spread_vs_de_bp=round((y10 - 2.30) * 100, 1),
                    cds_bp=cds,
                    is_investment_grade=ig,
                    curve_inverted=_inverted(y10, y2),
                    updated_at=_as_of(),
                )
            )

        y10s = sorted(r.yield_10y for r in rows if r.yield_10y is not None)
        ig_count = sum(1 for r in rows if r.is_investment_grade)
        hy_count = len(rows) - ig_count
        cds_rows = [(r.country, r.cds_bp) for r in rows if r.cds_bp is not None]
        max_cds = max(cds_rows, key=lambda t: t[1]) if cds_rows else None

        if y10s:
            highest = max(((r.country, r.yield_10y) for r in rows if r.yield_10y is not None), key=lambda t: t[1])
            lowest = min(((r.country, r.yield_10y) for r in rows if r.yield_10y is not None), key=lambda t: t[1])
        else:
            highest = lowest = None

        summary = SovereignListSummary(
            count=len(rows),
            median_10y=y10s[len(y10s) // 2] if y10s else None,
            median_policy=None,
            highest_10y=highest,
            lowest_10y=lowest,
            inverted_count=sum(1 for r in rows if r.curve_inverted),
            ig_count=ig_count,
            hy_count=hy_count,
            widest_cds=max_cds,
            updated_at=_as_of(),
        )
        return SovereignList(summary=summary, rows=rows)

    def detail(self, country: str) -> SovereignDetail | None:
        row = _resolve(country)
        if row is None:
            return None
        (country_name, iso3, sp, m, f, y10, y2, pol, cpi, cds) = row

        levels_now = _tenor_levels(y10, y2)
        sorted_y10 = sorted(r[5] for r in _MOCK if r[5] is not None)
        rank = None
        try:
            rank = len(sorted_y10) - sorted_y10.index(y10)  # 1 = highest yield
        except ValueError:
            rank = None
        labels = [("Now", 0.0), ("1M ago", -0.12), ("6M ago", -0.05), ("12M ago", 0.10)]
        snapshots: list[CurveSnapshot] = []
        for label, delta in labels:
            pts = [
                YieldPoint(tenor=t, yield_pct=round(max(0.0, v + delta), 3), source="mock", as_of=_as_of())
                for t, v in levels_now.items()
            ]
            snapshots.append(CurveSnapshot(label=label, points=pts))

        maturities: list[MaturityRow] = []
        for tenor, val in levels_now.items():
            maturities.append(
                MaturityRow(
                    tenor=tenor,
                    yield_pct=val,
                    change_1m_bps=round((val - (val - 0.06)) * 100, 1),
                    change_6m_bps=round((val - (val - 0.02)) * 100, 1),
                    change_12m_bps=round((val - (val + 0.04)) * 100, 1),
                    as_of=_as_of(),
                )
            )

        changes_bp = {"1W": -3.1, "1M": -6.2, "3M": 8.4, "6M": -2.3, "YTD": 12.9, "1Y": 30.7}

        return SovereignDetail(
            country=country_name,
            iso3=iso3,
            ratings=self.ratings(iso3),
            is_investment_grade=_is_ig(sp),
            yield_10y=y10,
            yield_rank=rank,
            policy_rate=pol,
            real_rate=_real_rate(y10, cpi),
            curve_10y2y_bps=round((y10 - y2) * 100, 1),
            cds_bp=cds,
            changes_bp=changes_bp,
            high_low_note=f"mock 52W range: {round(max(0.0, y10 - 0.5), 2)}% – {round(y10 + 0.55, 2)}%",
            history=_history(y10),
            maturities=maturities,
            curve_snapshots=snapshots,
            updated_at=_as_of(),
        )


_INSTANCE: SovereignDataProvider | None = None


def get_sovereign_provider() -> SovereignDataProvider:
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = MockSovereignProvider()
    return _INSTANCE
    return datetime.now(timezone.utc).isoformat()