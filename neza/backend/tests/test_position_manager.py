"""The manager is what turns an open position into a booked result.

Every test here is a promise the old loop did not keep: a winner is partly
banked, a winner cannot become a loser, a target is taken, a stale idea is
closed, and a holding without a stop gets one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agents.manager import PRUNE_EMPTY_READS, PositionManagerAgent
from app.brokers import BrokerPosition, BrokerUnavailable, PaperBroker
from app.brokers.base import BrokerOrder
from app.db import init_db
from app.schemas.agent import Fill, Order, OrderStatus, Side
from app.services import exit_plan
from app.services import flags as flag_store
from app.services.market_data import options as options_feed

# Captured at import, which happens before the root conftest's autouse fixture
# replaces them. The suite stubs the flag store out so no test touches the real
# SystemFlag table — but the exit contract *is* a flag row, and the manager is
# only testable if the contract it writes can be read back. This module restores
# the real store, pointed at a throwaway in-memory database.
_REAL_GET_FLAG = flag_store.get_flag
_REAL_SET_FLAG = flag_store.set_flag

ENTRY = 1463.0
STOP = 1400.0          # R = 63
TARGET = 1600.0


@pytest.fixture(autouse=True)
def _real_flags_over_an_in_memory_db(monkeypatch) -> None:
    init_db("sqlite://")
    monkeypatch.setattr(flag_store, "get_flag", _REAL_GET_FLAG)
    monkeypatch.setattr(flag_store, "set_flag", _REAL_SET_FLAG)
    yield


def _broker(qty: float = 0.04) -> PaperBroker:
    broker = PaperBroker(max_fill_per_order=1000)
    broker.place_order(Order(symbol="ETH/USD", side=Side.BUY, quantity=qty, reference_price=ENTRY))
    return broker


def _save_plan(**overrides) -> exit_plan.ExitPlan:
    fields = dict(
        symbol="ETH/USD",
        side="buy",
        entry=ENTRY,
        stop=STOP,
        target=TARGET,
        atr=(ENTRY - STOP) / 2,
        risk_per_unit=ENTRY - STOP,
        quantity=0.04,
        opened_at=datetime.now(timezone.utc).isoformat(),
    )
    fields.update(overrides)
    plan = exit_plan.ExitPlan(**fields)
    exit_plan.save(plan)
    return plan


def _held(broker: PaperBroker, symbol: str = "ETH/USD") -> float:
    for position in broker.get_positions():
        if position.symbol == symbol:
            return position.quantity
    return 0.0


def _resting_stops(broker: PaperBroker) -> list:
    return [o for o in broker.get_orders(status="open") if o.type in {"stop", "stop_limit"}]


def _resting_targets(broker: PaperBroker) -> list:
    return [o for o in broker.get_orders(status="open") if o.type == "limit"]


def test_half_is_banked_at_one_r_and_the_stop_moves_to_breakeven() -> None:
    broker = _broker()
    _save_plan()
    price = ENTRY + (ENTRY - STOP)  # +1R

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": price})

    assert [a.action for a in actions] == ["partial"]
    assert actions[0].quantity == pytest.approx(0.02)
    assert _held(broker) == pytest.approx(0.02)

    plan = exit_plan.load("ETH/USD")
    assert plan is not None
    assert plan.partial_done is True
    assert plan.stop == pytest.approx(ENTRY), "stop must be at breakeven after banking half"

    stops = _resting_stops(broker)
    assert len(stops) == 1
    assert stops[0].quantity == pytest.approx(0.02), "the stop must cover the remainder, not the old size"
    assert len(_resting_targets(broker)) == 1, "the profit leg must be re-armed for the remainder"


def test_stop_trails_behind_a_running_trade() -> None:
    broker = _broker()
    _save_plan(partial_done=True, peak=ENTRY)
    price = ENTRY + 2 * (ENTRY - STOP)  # +2R — the trail arms, target not yet hit

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": price})

    assert [a.action for a in actions] == ["trail"]
    expected = price - exit_plan.TRAIL_R_MULT * (ENTRY - STOP)
    assert actions[0].stop == pytest.approx(expected)
    assert _resting_stops(broker)[0].quantity == pytest.approx(0.04)
    assert exit_plan.load("ETH/USD").stop == pytest.approx(expected)


def test_target_closes_the_position_and_forgets_the_plan() -> None:
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET + 5})
    assert [a.action for a in actions] == ["target"]
    assert _held(broker) == 0.0
    assert exit_plan.load("ETH/USD") is None
    assert _resting_stops(broker) == [], "exit legs must not outlive the position"


def test_bad_news_closes_before_the_stop_has_to() -> None:
    """The stop bounds the loss; a name that gaps cannot be bounded by one."""
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(
        prices={"ETH/USD": 1450.0}, news_scores={"ETH/USD": -0.8}
    )
    assert [a.action for a in actions] == ["news_exit"]
    assert _held(broker) == 0.0


def test_time_stop_closes_a_stale_idea() -> None:
    broker = _broker()
    _save_plan(
        max_hold_days=5,
        opened_at=(datetime.now(timezone.utc) - timedelta(days=6)).isoformat(),
    )
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": 1460.0})
    assert [a.action for a in actions] == ["time_stop"]
    assert _held(broker) == 0.0


def test_a_price_through_the_stop_is_honoured_even_without_a_working_order() -> None:
    """If the venue never placed the stop, the manager is the stop."""
    broker = _broker()
    _save_plan()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": 1390.0})
    assert [a.action for a in actions] == ["stop_out"]
    assert _held(broker) == 0.0


def test_an_unmanaged_holding_gets_a_stop_and_a_target() -> None:
    """A manual or legacy position must not sit unmanaged."""
    broker = _broker()
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})
    assert [a.action for a in actions] == ["protect"]
    plan = exit_plan.load("ETH/USD")
    assert plan is not None
    assert plan.stop < ENTRY < plan.target
    assert len(_resting_stops(broker)) == 1
    assert len(_resting_targets(broker)) == 1


def test_a_sell_can_never_exceed_the_held_quantity() -> None:
    """Reduce-only: a stale plan must not turn an exit into a short."""
    broker = _broker(qty=0.02)      # broker holds less than the plan recorded
    _save_plan(quantity=10.0)
    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET + 5})
    assert actions[0].quantity == pytest.approx(0.02)
    assert _held(broker) == 0.0


def test_flat_position_is_left_alone() -> None:
    broker = PaperBroker()
    _save_plan()
    assert PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": TARGET}) == []


def test_a_plan_for_a_symbol_nothing_holds_is_dropped() -> None:
    """A plan outlives its position otherwise, and the dashboard draws its levels.

    A close this agent performs clears the plan itself. A position that ended at
    the venue's own stop, or in a flatten, did not: four stale plans had piled
    up, so `/api/portfolio/exit-plans` listed ten plans for six positions.
    """
    broker = _broker()                                   # holds ETH/USD only
    _save_plan()
    _save_plan(
        symbol="JNJ",
        entry=150.0,
        stop=140.0,
        target=170.0,
        atr=5.0,
        risk_per_unit=10.0,
        quantity=0.2,
    )
    assert exit_plan.load("JNJ") is not None

    for _ in range(PRUNE_EMPTY_READS):
        PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert exit_plan.load("JNJ") is None, "a plan with no position behind it is noise"
    assert exit_plan.load("ETH/USD") is not None, "the held position keeps its contract"


def test_an_orphan_plan_is_dropped_even_when_nothing_needs_doing() -> None:
    """Pruning is a book read, not a side effect of an action being taken."""
    broker = PaperBroker()                               # nothing held at all
    _save_plan(symbol="XOM", entry=110.0, stop=100.0, target=130.0, atr=4.0, risk_per_unit=10.0)

    for _ in range(PRUNE_EMPTY_READS):
        PositionManagerAgent(broker=broker).manage()

    assert exit_plan.load("XOM") is None


def test_one_missed_book_read_does_not_rewrite_the_contract() -> None:
    """The plan is the trade's word, not a form the book refills each cycle.

    DOGE/USD opened on 2026-12-19 with a 0.0629 target and was adopted again at
    0.0601 on the 24th and 0.0596 on the 25th: a single empty position read
    dropped the plan, and the next cycle rebuilt it from the average entry and
    that day's ATR. The trade had not changed its mind — only its paperwork.
    """
    held = _broker()                                     # holds ETH/USD
    blind = PaperBroker()                                # the same book, one read later
    _save_plan()

    PositionManagerAgent(broker=blind).manage()

    plan = exit_plan.load("ETH/USD")
    assert plan is not None, "one empty read is a flicker, not a flat position"
    assert plan.target == pytest.approx(TARGET), "the target is not re-derived from today's ATR"
    assert plan.missed_reads == 1

    actions = PositionManagerAgent(broker=held).manage(prices={"ETH/USD": ENTRY})

    assert not any("adopted" in a.reason for a in actions), "the contract is not rebuilt"
    plan = exit_plan.load("ETH/USD")
    assert plan.target == pytest.approx(TARGET), "still the original contract"
    assert not any("adopted" in note for note in plan.history), "no new contract was written"
    assert plan.missed_reads == 0, "the read that found it resets the count"


def test_the_empty_reads_have_to_be_consecutive() -> None:
    """Two misses, one read that finds it, two more: the count starts over."""
    held = _broker()
    blind = PaperBroker()
    _save_plan()

    for _ in range(PRUNE_EMPTY_READS - 1):
        PositionManagerAgent(broker=blind).manage()
    assert exit_plan.load("ETH/USD") is not None, "two empty reads are not an orphan yet"

    PositionManagerAgent(broker=held).manage(prices={"ETH/USD": ENTRY})   # seen again
    for _ in range(PRUNE_EMPTY_READS - 1):
        PositionManagerAgent(broker=blind).manage()
    assert exit_plan.load("ETH/USD") is not None, "the run restarted from the read that found it"

    PositionManagerAgent(broker=blind).manage()
    assert exit_plan.load("ETH/USD") is None, "three in a row is a position that is gone"


def test_a_plan_without_a_resting_stop_is_re_armed() -> None:
    """A record of a stop is not a stop.

    The venue can reject a placement (a sub-penny price, an outage) after the
    plan was written, leaving the position naked while every record says it is
    managed. Three live positions sat in exactly that state with no resting
    order at all.
    """
    broker = _broker()
    _save_plan()

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert [a.action for a in actions] == ["protect"]
    assert actions[0].stop == pytest.approx(STOP)
    stops = _resting_stops(broker)
    assert len(stops) == 1, "re-arming must place a stop, and only one"
    assert stops[0].quantity == pytest.approx(0.04)
    assert len(_resting_targets(broker)) == 1


def test_a_resting_stop_is_never_doubled() -> None:
    broker = _broker()
    _save_plan()
    broker.place_protective_stop("ETH/USD", 0.04, STOP)

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert actions == [], "a position that is already protected needs no action"
    assert len(_resting_stops(broker)) == 1, "two stops would sell the position twice"


def test_a_stop_that_no_longer_covers_the_position_is_replaced() -> None:
    """Coverage, not existence.

    Adding to a winner is exactly when the loop buys more, and the stop placed
    before that add covers only the shares that existed then. A manager that asks
    "is there a stop?" answers yes while the newest units are naked, so it has to
    ask "how much of the position does the stop cover?".
    """
    broker = _broker(qty=0.04)
    _save_plan(quantity=0.04)
    broker.place_protective_stop("ETH/USD", 0.01, STOP)   # three quarters uncovered

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert [a.action for a in actions] == ["protect"]
    assert "covered only" in actions[0].reason
    stops = _resting_stops(broker)
    assert len(stops) == 1, "the short stop is replaced, never added to"
    assert stops[0].quantity == pytest.approx(0.04)


def test_a_stop_within_a_hair_of_the_position_is_left_alone() -> None:
    """Venue precision truncates a quantity, leaving billionths uncovered.

    Re-arming over that would cancel and replace the stop on every single cycle.
    """
    broker = _broker(qty=0.04)
    _save_plan(quantity=0.04)
    broker.place_protective_stop("ETH/USD", 0.03999999, STOP)

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert actions == []
    assert len(_resting_stops(broker)) == 1


class _ShutVenueBroker(PaperBroker):
    """A book with an order resting at the venue because the market is shut.

    Alpaca holds every share a resting sell covers, so a stop armed against the
    position that order is closing is answered 403 "insufficient qty available
    for order" — which four positions logged once a minute for an hour and a
    half after the operator closed them pre-open.
    """

    def __init__(self) -> None:
        super().__init__(max_fill_per_order=1000)
        self.resting: list[BrokerOrder] = []
        self.arm_attempts: list[str] = []

    def place_protective_stop(self, symbol: str, quantity: float, stop_price: float):
        self.arm_attempts.append(symbol)
        raise BrokerUnavailable("Alpaca POST /v2/orders -> 403: insufficient qty available")

    def get_orders(self, status: str = "all", limit: int = 50):
        if status == "open":
            return list(self.resting)
        return super().get_orders(status=status, limit=limit)

    def rest_sell(self, order_type: str, quantity: float = 0.04) -> None:
        self.resting.append(
            BrokerOrder(
                id="close_1",
                symbol="ETH/USD",
                side="sell",
                quantity=quantity,
                type=order_type,
                time_in_force="day",
                status="accepted",
                submitted_at=datetime.now(timezone.utc).isoformat(),
            )
        )


def _shut_venue() -> _ShutVenueBroker:
    broker = _ShutVenueBroker()
    broker.place_order(Order(symbol="ETH/USD", side=Side.BUY, quantity=0.04, reference_price=ENTRY))
    _save_plan()
    return broker


def test_a_close_working_at_the_venue_is_left_alone() -> None:
    """An exit in flight is not a position to protect, it is a position leaving.

    Arming a stop for it is refused 403 on every cycle, and a second exit would
    sell the position twice if both happened to fill.
    """
    broker = _shut_venue()
    broker.rest_sell("market")

    actions = PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert actions == [], "nothing to do for a position already on its way out"
    assert broker.arm_attempts == [], "arming against a working close is a 403 every cycle"


def test_a_resting_take_profit_does_not_hold_the_stop_back() -> None:
    """A limit sell is the target, not the exit: it leaves the downside open."""
    broker = _shut_venue()
    broker.rest_sell("limit")

    PositionManagerAgent(broker=broker).manage(prices={"ETH/USD": ENTRY})

    assert broker.arm_attempts == ["ETH/USD"], "the stop must still be armed"


class _DustBroker(_ShutVenueBroker):
    """A book whose only row is the residue a fully sold crypto position leaves."""

    def __init__(self, residue: float = 1e-09) -> None:
        super().__init__()
        self.residue = residue

    def get_positions(self):
        return [
            BrokerPosition(
                symbol="XRPUSD",
                quantity=self.residue,
                avg_entry_price=2.0,
                market_value=0.0,
                asset_class="crypto",
            )
        ]


@pytest.mark.parametrize("residue", [1e-09, 7e-09, 9e-09])
def test_dust_left_by_a_full_sell_is_not_a_position(residue: float) -> None:
    """A sold crypto position leaves a sliver behind, and the venue calls it nothing.

    Alpaca truncates qty to eight decimals, so an order for anything under
    1e-08 is sent as "0" and refused 422 "qty must be > 0" — every tick,
    indefinitely, because a strict `<` let the residue through as held while the
    plan pruner compared inclusively and had already called the symbol flat. XRP
    sat in exactly that state after being sold out, warning once a minute.
    """

    broker = _DustBroker(residue=residue)
    _save_plan(symbol="XRP/USD")

    actions = [PositionManagerAgent(broker=broker).manage(prices={"XRP/USD": ENTRY})
               for _ in range(PRUNE_EMPTY_READS)]

    assert actions == [[]] * PRUNE_EMPTY_READS, "dust is nothing to manage"
    assert broker.arm_attempts == [], f"an order for {residue:g} is a 422, not a stop"
    assert exit_plan.load("XRP/USD") is None, "and the plan it left is an orphan"


# --- a long contract ---------------------------------------------------------
#
# An option has no resting leg at either venue — no stop to place, no target to
# leave behind — so every exit below is an order this manager sends itself. The
# contract also carries its own deadline: expiry is not a preference but the day
# an in-the-money contract would be exercised into shares nobody sized.

OPTION = "AAPL261218C00200000"
OPTION_EXPIRY = datetime(2026, 12, 18, tzinfo=timezone.utc)
OPTION_DEBIT = 500.0       # dollars per contract — the plan's unit
OPTION_ENTRY_PS = 5.0      # per share — the venue's unit


def _option_now() -> datetime:
    """Two months before expiry: no deadline anywhere near."""
    return datetime(2026, 10, 1, tzinfo=timezone.utc)


def _option_plan(**overrides) -> exit_plan.ExitPlan:
    fields = dict(
        symbol=OPTION,
        side="buy",
        entry=OPTION_DEBIT,
        stop=OPTION_DEBIT * (1.0 - exit_plan.OPTION_STOP_R),      # 250
        target=OPTION_DEBIT * (1.0 + exit_plan.OPTION_TARGET_R),  # 1000
        atr=OPTION_DEBIT * exit_plan.OPTION_DAILY_MOVE,
        risk_per_unit=OPTION_DEBIT * exit_plan.OPTION_STOP_R,
        quantity=3.0,
        opened_at=_option_now().isoformat(),
        max_hold_days=30,
        peak=OPTION_DEBIT,
        instrument="option",
        expiry="2026-12-18",
    )
    fields.update(overrides)
    plan = exit_plan.ExitPlan(**fields)
    exit_plan.save(plan)
    return plan


class _OptionBook:
    """A venue holding one contract at a chosen mark (dollars per contract).

    Both legs are recorded rather than raised, so a manager that wrongly tried
    to rest a stop on a contract is caught by an assertion instead of a log line.
    """

    name = "option_book"

    def __init__(
        self, mark: float, quantity: float = 3.0, avg_entry: float = OPTION_ENTRY_PS
    ) -> None:
        self.mark = mark
        self.quantity = quantity
        self.avg_entry = avg_entry
        self.orders: list = []
        self.stops: list = []
        self.targets: list = []

    def get_positions(self) -> list[BrokerPosition]:
        if not self.quantity:
            return []
        return [
            BrokerPosition(
                symbol=OPTION,
                quantity=self.quantity,
                avg_entry_price=self.avg_entry,
                market_value=round(self.mark * self.quantity, 2),
            )
        ]

    def place_order(self, order) -> Fill:
        sold = min(order.quantity, self.quantity)
        self.quantity -= sold
        self.orders.append(order)
        # A fill reports dollars per contract, like both real brokers.
        return Fill(
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=sold,
            fill_price=self.mark,
            slippage_bps=0.0,
            status=OrderStatus.FILLED,
        )

    def get_orders(self, status: str = "all", limit: int = 50) -> list:
        return []

    def cancel_order(self, order_id: str) -> bool:
        return True

    def place_protective_stop(self, symbol: str, quantity: float, price: float):
        self.stops.append((symbol, quantity, price))

    def place_take_profit(self, symbol: str, quantity: float, price: float):
        self.targets.append((symbol, quantity, price))


def test_an_unmanaged_contract_is_adopted_with_a_premium_stop_and_target() -> None:
    """The venue's per-share entry is multiplied exactly once — at adoption."""
    broker = _OptionBook(mark=OPTION_DEBIT)
    actions = PositionManagerAgent(broker=broker).manage(
        # A quote for the OCC symbol is ignored: an OCC symbol has no bar feed,
        # so the only honest price is the venue's own mark.
        prices={OPTION: 1.0, "AAPL": 200.0},
        now=_option_now(),
    )

    assert [a.action for a in actions] == ["protect"]
    assert actions[0].price == pytest.approx(OPTION_DEBIT)
    assert "adopted unmanaged contract" in actions[0].reason

    plan = exit_plan.load(OPTION)
    assert plan is not None
    assert plan.entry == pytest.approx(OPTION_DEBIT)     # $5.00/share × 100, once
    assert plan.stop == pytest.approx(OPTION_DEBIT * 0.5)
    assert plan.target == pytest.approx(OPTION_DEBIT * 2.0)
    assert plan.instrument == "option"
    assert plan.expiry == "2026-12-18"
    # Nothing was rested: a contract has nowhere to rest a leg.
    assert broker.orders == [] and broker.stops == [] and broker.targets == []


def test_a_premium_below_half_the_debit_is_closed() -> None:
    _option_plan()
    broker = _OptionBook(mark=240.0)          # below the 250 premium stop
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["stop_out"]
    assert actions[0].quantity == pytest.approx(3.0)
    order = broker.orders[0]
    assert order.side == Side.SELL
    # The outbound half of the one conversion: $240 per contract is a $2.40
    # quote per share, and the paper venue fills at whatever it is handed.
    assert order.reference_price == pytest.approx(2.4)
    assert order.time_in_force == "day"
    assert exit_plan.load(OPTION) is None      # flat → no orphan plan left behind


def test_a_double_closes_the_contract_at_the_market() -> None:
    _option_plan()
    broker = _OptionBook(mark=1000.0)         # the target
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["target"]
    order = broker.orders[0]
    assert order.order_type == "market"       # a resting limit would miss and linger
    assert order.quantity == pytest.approx(3.0)
    assert order.reference_price == pytest.approx(10.0)


def test_a_contract_inside_the_expiry_buffer_is_closed_before_it_can_be_exercised() -> None:
    _option_plan()
    broker = _OptionBook(mark=600.0)          # winning, neither stop nor target hit
    actions = PositionManagerAgent(broker=broker).manage(now=OPTION_EXPIRY - timedelta(days=1))

    assert [a.action for a in actions] == ["expiry"]
    assert "1d to expiry" in actions[0].reason
    assert len(broker.orders) == 1
    assert broker.quantity == 0.0


def test_expiry_day_is_a_hard_close() -> None:
    _option_plan()
    broker = _OptionBook(mark=900.0)
    actions = PositionManagerAgent(broker=broker).manage(now=OPTION_EXPIRY)

    assert [a.action for a in actions] == ["expiry"]
    assert "expires today" in actions[0].reason
    assert broker.quantity == 0.0


def test_a_stale_contract_is_closed_on_its_time_stop() -> None:
    _option_plan(opened_at=(_option_now() - timedelta(days=40)).isoformat(), max_hold_days=30)
    broker = _OptionBook(mark=550.0)
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["time_stop"]
    assert "40.0d" in actions[0].reason


def test_a_quiet_cycle_sends_nothing_and_rests_nothing() -> None:
    _option_plan()
    broker = _OptionBook(mark=550.0)          # between the stop and the target
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert actions == []
    assert broker.orders == [] and broker.stops == [] and broker.targets == []


def test_arming_a_contract_is_a_no_op_rather_than_a_failed_replace() -> None:
    """The venue refuses a leg on a contract, so arming asks for none."""
    plan = _option_plan()
    broker = _OptionBook(mark=OPTION_DEBIT)
    PositionManagerAgent(broker=broker)._arm(OPTION, plan, 3.0, OPTION_DEBIT)

    assert broker.stops == [] and broker.targets == [] and broker.orders == []


# --- taking the profit -------------------------------------------------------
# Waiting for the double is how a winner becomes a loser: theta is charged daily
# and a contract that has paid can go back to zero while the market is shut. So
# the contract ladder is the share ladder read in premium — bank at +1R (a 50%
# gain), leave the rest on a stop at the debit, and let that run to the double.


def test_a_half_gain_banks_contracts_and_moves_the_stop_to_the_debit() -> None:
    plan = _option_plan()                     # 3 contracts at a $500 debit
    broker = _OptionBook(mark=750.0)          # +1R: premium 50% above the debit
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["partial"]
    # Half of three contracts, rounded down: a contract cannot be split.
    assert actions[0].quantity == pytest.approx(1.0)
    order = broker.orders[0]
    assert order.side == Side.SELL
    assert order.quantity == pytest.approx(1.0)
    assert order.reference_price == pytest.approx(7.5)    # $750/contract per share
    assert order.time_in_force == "day"
    assert broker.quantity == pytest.approx(2.0)

    after = exit_plan.load(OPTION)
    assert after is not None
    assert after.partial_done is True
    assert after.stop == pytest.approx(plan.entry)        # breakeven on the rest
    assert "banked 1 at 1.00R" in after.history[-1]


def test_a_single_contract_is_banked_whole_at_a_half_gain() -> None:
    """There is nothing to halve, so the +1R rule takes the whole contract."""
    _option_plan(quantity=1.0)
    broker = _OptionBook(mark=750.0, quantity=1.0)
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["partial"]
    assert actions[0].quantity == pytest.approx(1.0)
    assert broker.quantity == 0.0
    assert exit_plan.load(OPTION) is None      # nothing left to manage


def test_the_banked_remainder_is_not_banked_twice_and_still_targets() -> None:
    _option_plan()
    broker = _OptionBook(mark=750.0)
    agent = PositionManagerAgent(broker=broker)
    agent.manage(now=_option_now())           # the bank
    assert len(broker.orders) == 1

    broker.mark = 800.0                       # still +1R, but already banked
    assert agent.manage(now=_option_now()) == []
    assert len(broker.orders) == 1

    broker.mark = 1000.0                      # the double closes what is left
    actions = agent.manage(now=_option_now())
    assert [a.action for a in actions] == ["target"]
    assert actions[0].quantity == pytest.approx(2.0)
    assert broker.quantity == 0.0


def test_the_banked_remainder_exits_at_the_debit_rather_than_at_a_loss() -> None:
    """After the bank the stop is the debit: a turn-round costs nothing."""
    _option_plan()
    broker = _OptionBook(mark=750.0)
    agent = PositionManagerAgent(broker=broker)
    agent.manage(now=_option_now())

    broker.mark = 450.0                       # under the breakeven stop
    actions = agent.manage(now=_option_now())
    assert [a.action for a in actions] == ["stop_out"]
    assert actions[0].quantity == pytest.approx(2.0)
    assert broker.quantity == 0.0
    assert exit_plan.load(OPTION) is None


class _RefusingBook(_OptionBook):
    """A venue that refuses every sell — the exit is sent and does not fill."""

    def place_order(self, order) -> Fill:
        self.orders.append(order)
        return Fill(
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=0.0,
            fill_price=0.0,
            slippage_bps=0.0,
            status=OrderStatus.REJECTED,
        )


def test_a_bank_that_does_not_fill_is_retried_on_the_next_cycle() -> None:
    plan = _option_plan()
    broker = _RefusingBook(mark=750.0)
    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["partial"]
    assert "not filled" in actions[0].reason
    assert broker.quantity == pytest.approx(3.0)          # nothing was sold
    retry = exit_plan.load(OPTION)
    assert retry is not None and retry.partial_done is False
    assert retry.stop == pytest.approx(plan.stop)         # stop not moved yet


# --- the premium, every cycle ------------------------------------------------
# The venue's own valuation is the mark, and it is read fresh every cycle. When
# it is missing the chain answers instead: a contract nobody can price is a
# contract nobody manages, and that is the one outcome a premium stop exists to
# prevent.


class _ValuelessBook(_OptionBook):
    """A venue that reports the contract without valuing it."""

    def get_positions(self) -> list[BrokerPosition]:
        if not self.quantity:
            return []
        return [
            BrokerPosition(
                symbol=OPTION,
                quantity=self.quantity,
                avg_entry_price=self.avg_entry,
                market_value=0.0,
            )
        ]


def _quoted(bid: float, ask: float) -> options_feed.OptionContract:
    return options_feed.OptionContract(
        symbol=OPTION,
        underlying="AAPL",
        expiry="2026-12-18",
        right="call",
        strike=200.0,
        bid=bid,
        ask=ask,
    )


def test_a_contract_the_venue_has_not_valued_is_priced_from_the_chain(monkeypatch) -> None:
    _option_plan()
    broker = _ValuelessBook(mark=240.0)      # under the 250 premium stop
    monkeypatch.setattr(
        options_feed, "quotes_for_expiry", lambda *a, **k: [_quoted(2.3, 2.5)]
    )

    actions = PositionManagerAgent(broker=broker).manage(now=_option_now())

    assert [a.action for a in actions] == ["stop_out"]
    # Mid of 2.30/2.50 is 2.40 a share, i.e. $240 a contract — the plan's unit.
    assert actions[0].price == pytest.approx(240.0)
    assert broker.orders[0].reference_price == pytest.approx(2.4)
    assert exit_plan.load(OPTION) is None


def test_a_contract_with_no_quote_anywhere_keeps_its_plan_for_the_next_cycle(monkeypatch) -> None:
    _option_plan()
    broker = _ValuelessBook(mark=240.0)
    monkeypatch.setattr(options_feed, "quotes_for_expiry", lambda *a, **k: [])

    assert PositionManagerAgent(broker=broker).manage(now=_option_now()) == []
    assert broker.orders == []
    assert exit_plan.load(OPTION) is not None     # the position is not forgotten

