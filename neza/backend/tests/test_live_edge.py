"""Unit tests for the live tape's verdict: what each strategy really realised.

The nightly review used to judge a rule only on its backtest, so a rule could
lose on every trade it took and be re-scored healthy. These tests pin the
replay (FIFO, R measured against the stop that was set at entry) and the
deliberately slow stand-down rule built on it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.db import get_session, init_db
from app.db.models import Trade
from app.services import live_edge as le

_T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _row(
    day: float,
    side: str,
    quantity: float,
    price: float,
    strategy: str | None = "breakout",
    stop: float | None = None,
    symbol: str = "DOGE/USD",
) -> SimpleNamespace:
    return SimpleNamespace(
        ts=_T0 + timedelta(days=day),
        symbol=symbol,
        side=side,
        quantity=quantity,
        price=price,
        stop_loss=stop,
        strategy=strategy,
    )


def _trip(r: float) -> dict:
    return {"strategy": "breakout", "exit_reason": "protective_stop", "r": r}


def test_round_trips_are_fifo_and_measured_in_r() -> None:
    """Two lots, one sell: the oldest lot closes first, each at its own R."""
    rows = [
        _row(0, "buy", 10, 100.0, stop=90.0),
        _row(1, "buy", 10, 110.0, stop=100.0),
        _row(2, "sell", 15, 120.0, strategy="protective_stop"),
    ]

    trips = le.round_trips(rows)

    assert len(trips) == 2
    first, second = trips
    assert (first["entry"], first["quantity"], first["r"]) == (100.0, 10, 2.0)
    assert (second["entry"], second["quantity"], second["r"]) == (110.0, 5, 1.0)
    assert all(t["strategy"] == "breakout" for t in trips)
    # The sell row's own `strategy` is the reason, not the rule that opened it.
    assert all(t["exit_reason"] == "protective_stop" for t in trips)
    assert first["holding_days"] == 2.0


def test_a_trip_without_a_stop_is_counted_but_left_unscored() -> None:
    """No stop, no denominator: an invented one would be an invented verdict."""
    trips = le.round_trips(
        [
            _row(0, "buy", 10, 100.0, stop=None),
            _row(1, "sell", 10, 95.0, strategy="protective_stop"),
        ]
    )

    assert len(trips) == 1
    assert trips[0]["r"] is None
    record = le.by_strategy(trips)["breakout"]
    assert record["round_trips"] == 1
    assert record["scored"] == 0
    assert record["avg_r"] is None
    assert record["verdict"] == "no live record"
    assert le.note(record) == "live: 1 round trips, none with a usable stop"


def test_a_sell_with_no_lot_is_skipped_not_invented() -> None:
    trips = le.round_trips([_row(0, "sell", 5, 100.0, strategy="protective_stop")])
    assert trips == []


def test_a_sell_row_is_attributed_to_the_rule_that_opened_the_lot() -> None:
    """The manager books exits under the exit reason; the trip keeps the entry's rule."""
    rows = [
        _row(0, "buy", 4, 50.0, strategy="rsi2_trend_reversal", stop=45.0),
        _row(1, "sell", 4, 55.0, strategy="target"),
    ]
    trip = le.round_trips(rows)[0]
    assert trip["strategy"] == "rsi2_trend_reversal"
    assert trip["exit_reason"] == "target"


def test_a_buy_with_no_strategy_is_unattributed_not_a_rule() -> None:
    trips = le.round_trips(
        [
            _row(0, "buy", 1, 100.0, strategy=None, stop=90.0),
            _row(1, "sell", 1, 110.0, strategy="target"),
        ]
    )
    assert trips[0]["strategy"] == le.UNATTRIBUTED
    assert le.by_strategy(trips)[le.UNATTRIBUTED]["round_trips"] == 1


def test_twenty_losing_round_trips_is_the_floor_for_a_verdict() -> None:
    """Nineteen losses are an anecdote; the twentieth lets the tape speak."""
    nineteen = le.by_strategy([_trip(-1.0)] * 19)["breakout"]
    assert nineteen["verdict"] == "too few to say"
    assert le.disagrees(nineteen) is False

    twenty = le.by_strategy([_trip(-1.0)] * 20)["breakout"]
    assert twenty["round_trips"] == 20
    assert twenty["avg_r"] == -1.0
    assert twenty["verdict"] == "tape disagrees"
    assert le.disagrees(twenty) is True
    assert le.note(twenty) == "live: 20 round trips, mean -1.00R±0.00 — tape disagrees"


def test_a_mean_inside_its_error_bar_does_not_stand_a_rule_down() -> None:
    """Half winners, half losers: the tape is inconclusive, not against the rule."""
    noisy = [_trip(-1.0)] * 10 + [_trip(0.8)] * 10
    record = le.by_strategy(noisy)["breakout"]
    assert record["avg_r"] == pytest.approx(-0.1, abs=1e-3)
    assert record["se_r"] == pytest.approx(0.206, abs=1e-3)
    assert record["verdict"] == "inconclusive"
    assert le.disagrees(record) is False


def test_a_mean_that_clears_its_error_bar_agrees_with_the_rule() -> None:
    record = le.by_strategy([_trip(1.0)] * 20)["breakout"]
    assert record["verdict"] == "tape agrees"
    assert record["win_rate"] == 1.0
    assert record["total_r"] == 20.0


def test_the_exit_breakdown_says_which_rung_earned_the_r() -> None:
    trips = [
        {"strategy": "breakout", "exit_reason": "target", "r": 2.5},
        {"strategy": "breakout", "exit_reason": "target", "r": 1.5},
        {"strategy": "breakout", "exit_reason": "protective_stop", "r": -1.0},
    ]
    exits = le.by_strategy(trips)["breakout"]["exits"]
    assert exits["target"] == {"n": 2, "avg_r": 2.0}
    assert exits["protective_stop"] == {"n": 1, "avg_r": -1.0}


@pytest.fixture()
def _memory_db():
    init_db("sqlite://")
    yield


def test_scorecard_rebuilds_the_record_from_the_trade_log(_memory_db) -> None:
    """The scorecard is the trade log replayed — nothing else to keep in sync."""
    session = get_session()
    rows = [
        _row(0, "buy", 10, 100.0, stop=90.0),
        _row(1, "sell", 10, 95.0, strategy="protective_stop"),
    ]
    for index in range(2, 6):
        rows.append(_row(index, "buy", 1, 100.0, symbol="BTC/USD", stop=90.0))
        rows.append(_row(index + 0.5, "sell", 1, 120.0, strategy="target", symbol="BTC/USD"))
    for row in rows:
        session.add(
            Trade(
                run_id=row.strategy,
                ts=row.ts,
                symbol=row.symbol,
                side=row.side,
                strategy=row.strategy,
                quantity=row.quantity,
                price=row.price,
                stop_loss=row.stop_loss,
                decision_json="{}",
            )
        )
    session.commit()
    session.close()

    card = le.scorecard()

    breakout = card["strategies"]["breakout"]
    assert breakout["round_trips"] == 5
    assert breakout["exits"]["target"] == {"n": 4, "avg_r": 2.0}
    assert breakout["exits"]["protective_stop"] == {"n": 1, "avg_r": -0.5}
    assert card["round_trips"] == 5
    assert card["scored"] == 5
    assert card["unattributed"] is None
    assert card["min_round_trips"] == le.MIN_ROUND_TRIPS
