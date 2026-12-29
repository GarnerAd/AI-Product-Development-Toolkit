"""Composing books: lifting a single-name rule onto the panel, and blending.

The question these serve is "does this rule add anything alongside the ones that
already trade", so what is pinned here is the arithmetic of putting two rules on
one account — a shared budget stays one position, additive sleeves keep their
own — and the two conventions that make the lift honest: a short answer is not
a position execution could hold, and a rule that wants nothing is cash rather
than NaN.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.backtest import portfolios


def _dates(n: int = 5) -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-02", periods=n)


def _closes(n: int = 5) -> dict[str, pd.Series]:
    """Three names that climb at different rates, so a rule can prefer one."""
    index = _dates(n)
    return {
        "AAA": pd.Series(np.linspace(100.0, 140.0, n), index=index),
        "BBB": pd.Series(np.linspace(100.0, 120.0, n), index=index),
        "CCC": pd.Series(100.0, index=index),
    }


def _above(close: pd.Series, params: dict) -> pd.Series:
    return (close > float(params["level"])).astype(float)


def _book(weights: dict[str, float], n: int = 5) -> pd.DataFrame:
    return pd.DataFrame(weights, index=_dates(n))


# --- the lift ----------------------------------------------------------------


def test_a_lifted_rule_holds_each_name_it_wants_at_one_name_s_size() -> None:
    sleeve = portfolios.sleeve(_above, _closes(), {"level": 115.0}, slots=2)

    # Row 0: nothing is above 115 yet.
    assert sleeve.iloc[0].abs().sum() == 0.0
    # Row 2: only AAA is, and one name is worth half the book, not the whole of it.
    assert sleeve.iloc[2]["AAA"] == pytest.approx(0.5)
    # Row 4: AAA (140) and BBB (120) both are, and CCC never is.
    last = sleeve.iloc[-1]
    assert last["AAA"] == pytest.approx(0.5)
    assert last["BBB"] == pytest.approx(0.5)
    assert last["CCC"] == 0.0


def test_a_name_joining_does_not_re_weight_the_names_already_held() -> None:
    """Each name is its own position, sized once — as the live path holds it."""
    sleeve = portfolios.sleeve(_above, _closes(), {"level": 115.0}, slots=2)

    # BBB joins on the last bar and AAA is left exactly where it was: the book
    # grows by a position instead of being re-divided between the two.
    assert sleeve.iloc[2]["AAA"] == pytest.approx(0.5)
    assert sleeve.iloc[-1]["AAA"] == sleeve.iloc[2]["AAA"]
    assert sleeve.iloc[-1]["BBB"] == pytest.approx(0.5)


def test_a_book_wider_than_the_rule_s_breadth_is_spread_not_levered() -> None:
    sleeve = portfolios.sleeve(_above, _closes(), {"level": 115.0}, slots=1)

    # The last bar wants two names on a one-name budget: half each, not twice.
    assert sleeve.iloc[-1]["AAA"] == pytest.approx(0.5)
    assert sleeve.iloc[-1]["BBB"] == pytest.approx(0.5)
    assert portfolios.gross(sleeve).max() == pytest.approx(1.0)


def test_a_lifted_sleeve_never_exceeds_one_normal_position() -> None:
    for slots in (None, 1.0, 3.0):
        sleeve = portfolios.sleeve(_above, _closes(), {"level": 100.0}, slots=slots)
        assert portfolios.gross(sleeve).max() <= 1.0 + 1e-12


def test_a_short_answer_is_not_a_position() -> None:
    closes = _closes()

    def long_or_short(close: pd.Series, params: dict) -> pd.Series:
        return pd.Series(np.where(close > 130.0, 1.0, -1.0), index=close.index)

    sleeve = portfolios.sleeve(long_or_short, closes, slots=1)

    # Execution buys rather than shorts, so the short side is not a holding —
    # and the name that is long is held whole, not diluted by the ones that are not.
    assert sleeve.iloc[-1]["AAA"] == pytest.approx(1.0)
    assert sleeve.iloc[-1]["BBB"] == 0.0
    assert sleeve.iloc[-1]["CCC"] == 0.0
    assert (sleeve.to_numpy() >= 0.0).all()


def test_a_rule_that_wants_nothing_is_cash_rather_than_nan() -> None:
    sleeve = portfolios.sleeve(lambda close, params: pd.Series(0.0, index=close.index), _closes())
    assert sleeve.shape == (5, 3)
    assert sleeve.isna().sum().sum() == 0
    assert sleeve.abs().sum().sum() == 0.0
    assert portfolios.held_share(sleeve) == 0.0


# --- shared budget -----------------------------------------------------------


def test_blending_two_books_splits_one_position_between_them() -> None:
    shared = portfolios.blend([_book({"AAA": 1.0}), _book({"BBB": 1.0})], [0.5, 0.5])

    assert shared["AAA"].eq(0.5).all()
    assert shared["BBB"].eq(0.5).all()
    # The budget is one normal position, whichever way it was split.
    assert np.allclose(portfolios.gross(shared).to_numpy(), 1.0)
    assert portfolios.held_share(shared) == 1.0


def test_a_weight_of_zero_leaves_a_book_out_entirely() -> None:
    solo = portfolios.blend([_book({"AAA": 1.0}), _book({"BBB": 1.0})], [1.0, 0.0])

    assert solo["AAA"].eq(1.0).all()
    assert solo["BBB"].abs().sum() == 0.0
    assert np.allclose(portfolios.gross(solo).to_numpy(), 1.0)


def test_blend_weights_must_match_the_books() -> None:
    with pytest.raises(ValueError):
        portfolios.blend([_book({"AAA": 1.0}), _book({"BBB": 1.0})], [1.0])
    with pytest.raises(ValueError):
        portfolios.blend([])


# --- additive sleeves --------------------------------------------------------


def test_additive_sleeves_each_keep_their_own_position() -> None:
    together = portfolios.add(_book({"AAA": 1.0}), _book({"BBB": 1.0}))

    assert together["AAA"].eq(1.0).all()
    assert together["BBB"].eq(1.0).all()
    assert np.allclose(portfolios.gross(together).to_numpy(), 2.0)


def test_a_name_both_sleeves_want_is_stated_twice() -> None:
    together = portfolios.add(_book({"AAA": 1.0}), _book({"AAA": 1.0, "BBB": 1.0}))

    assert together["AAA"].eq(2.0).all()
    assert together["BBB"].eq(1.0).all()


def test_adding_a_sleeve_with_no_book_changes_nothing() -> None:
    book = _book({"AAA": 0.5, "BBB": 0.5})
    empty = pd.DataFrame(0.0, index=_dates(), columns=list(book.columns))
    assert portfolios.add(book, empty).equals(book)


def test_books_on_different_dates_and_names_align() -> None:
    early = pd.DataFrame({"AAA": [1.0, 1.0]}, index=_dates()[:2])
    late = pd.DataFrame({"BBB": [1.0]}, index=_dates()[4:5])

    together = portfolios.add(early, late)

    # A book is a set of dated targets, not a daily holding record — the engine
    # carries a target forward onto the bars a book never mentions — so the sum
    # is keyed on the dates either book names, not on a calendar.
    assert list(together.columns) == ["AAA", "BBB"]
    assert list(together.index) == list(_dates()[0:2]) + [_dates()[4]]
    # The early book's target is restated on the date the late book appears,
    # rather than falling to cash for want of a row.
    assert together["AAA"].eq(1.0).all()
    assert together["BBB"].iloc[:2].eq(0.0).all()
    assert together["BBB"].iloc[2] == 1.0


def test_a_sparse_book_is_carried_forward_before_it_is_summed() -> None:
    sparse = pd.DataFrame({"AAA": [1.0, np.nan, np.nan, np.nan]}, index=_dates(4))
    assert portfolios.blend([sparse], [0.5])["AAA"].eq(0.5).all()


# --- what the engine then does with it --------------------------------------


def test_the_engine_holds_a_shared_name_once_even_when_two_sleeves_want_it() -> None:
    """`run_panel` clips a per-symbol weight to 1; the live path would hold two."""
    from app.services.backtest.engine import BacktestEngine

    closes = _closes(30)
    both = _book({"AAA": 1.0}, n=30)
    run = BacktestEngine().run_panel(closes, portfolios.add(both, both), closes["AAA"])

    assert float(run.positions.max()) == pytest.approx(1.0)

