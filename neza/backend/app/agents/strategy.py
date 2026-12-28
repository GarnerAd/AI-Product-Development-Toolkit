"""StrategyAgent — selects a strategy per candidate and runs the backtest gate.

Candidates that fail the gate are returned with `backtest_passed=False` and are
therefore never tradable; only gated-passing candidates reach the DecisionAgent.

Two honesty rules apply here:
  * the gate is only ever fed REAL price history (`universe.real_close_series`);
    a seeded random walk can pass a momentum gate by luck, so a symbol with no
    real bars is refused rather than scored,
  * a strategy disabled by the nightly review is skipped with a reason, and an
    accepted walk-forward parameterisation is used instead of the default.

Options are an expression, not a strategy: no rule here trades contracts. A
gated proposal only grants permission to be *expressed* in a long option (see
`_instrument`), and only when the deployment has armed them. Basket legs stay
shares — a multi-name book expressed in contracts would multiply one contract
selection by every leg.
"""
from __future__ import annotations

import json
import logging

import numpy as np

from ..config import get_settings
from ..schemas.agent import (
    DEFAULT_OPTION_DTE_MAX,
    DEFAULT_OPTION_DTE_MIN,
    AgentRole,
    AnalystReport,
    Side,
    StrategyProposal,
    WatchCandidate,
)
from ..services import stake, universe
from ..services.backtest import strategies as registry
from ..services.backtest.gate import BacktestGate
from ..services.indicators.technical import autocorrelation
from .base import BaseAgent

logger = logging.getLogger(__name__)

# (strategy_id, params) candidates per regime family.
#
# Each family declares exactly ONE member, and the regime picks which rule is
# tested; it does not shop among them. The gate's deflation charges the
# expected best Sharpe over the trials, scaled by the sample length: a second
# candidate costs ~0.05 of excess at 868 bars, and every extra candidate
# *lowers* the excess of the one that survives. Keeping one rule per family
# keeps the trial count at 1 and the luck bar at 0. The five live single-name
# rules each own a regime instead of competing inside one:
#
#   mean_reverting  ac < -0.08                       mean_reversion
#   high_vol        63-day vol > 40%                 tsmom_vol_target
#   trending        ac > 0.06 or the market trending momentum_n
#   default         neither trend nor reversion      rsi2_trend_reversal
#   crypto          PAIR/USD                         breakout
#
# Previously every "default" symbol also went to momentum_n, so one rule did
# all the proposing and tsmom_vol_target / rsi2_trend_reversal — both kept
# enabled by the nightly review — were never asked. momentum_12_1 is not in
# the table on purpose: the registry marks it `live: False` (backtest only).
_FAMILIES: dict[str, list[tuple[str, dict]]] = {
    "trending": [("momentum_n", {"lookback": 90})],
    "mean_reverting": [("mean_reversion", {"window": 20, "entry": 1.5})],
    "high_vol": [("tsmom_vol_target", {"target_vol": 0.15, "vol_window": 63})],
    "default": [("rsi2_trend_reversal", {"rsi_entry": 10, "rsi_exit": 60, "trend_ma": 200, "max_hold": 5})],
    # Crypto gets Donchian breakout at its default 55-day lookback: the only
    # rule with positive out-of-sample Sharpe on all four pairs, and
    # regime-agnostic — long above the channel, short below.
    "crypto": [("breakout", {"lookback": 55})],
}

_ENTRY_RULES = {
    "momentum_12_1": "close > prior close over 21/252 lookback",
    "momentum_n": "close > N-day prior close",
    "mean_reversion": "z-score exits |z| > entry",
    "breakout": "close breaks N-day high",
    "tsmom_vol_target": "21/63/126-day momentum positive, sized to target vol",
    "rsi2_trend_reversal": "2-period RSI washed out above the 200-day average",
    "xsec_momentum": "top-3 trailing-return names in the universe",
    "pairs_statarb": "pair spread z-score beyond ±entry",
}

_HOLDING_DAYS = {
    "rsi2_trend_reversal": 5,
    "xsec_momentum": 21,
    "pairs_statarb": 20,
}

MIN_BARS = 120
# Own-volatility threshold (annualised, 63 sessions) above which an instrument
# gets the vol-targeted rule: at that level the size has to shrink and grow
# with the tape, which is the one thing tsmom_vol_target is built to do.
HIGH_VOL = 0.40
VOL_WINDOW = 63


class StrategyAgent(BaseAgent):
    role = AgentRole.STRATEGY

    def __init__(self, gate: BacktestGate | None = None) -> None:
        super().__init__("StrategyAgent")
        self.gate = gate or BacktestGate()

    @staticmethod
    def _family(report: AnalystReport, returns, symbol: str = "") -> str:
        # Crypto pairs are 24/7 and fat-tailed; equity regime labels (built from
        # the SPY series) do not describe them, so they take their own family.
        if "/" in symbol:
            return "crypto"
        ac = autocorrelation(returns)
        if ac < -0.08:
            return "mean_reverting"
        # The instrument's own volatility, not the market's: a 50%-vol name is
        # sized by the vol-targeted rule whatever the index is doing.
        r = np.asarray(returns, dtype=float)
        r = r[~np.isnan(r)][-VOL_WINDOW:]
        if r.size >= 20 and float(np.std(r, ddof=1) * np.sqrt(252.0)) > HIGH_VOL:
            return "high_vol"
        if ac > 0.06 or report.trending >= 0.5:
            return "trending"
        # Neither trending nor reverting: a choppy tape gets the pullback rule.
        return "default"

    @staticmethod
    def _state(strategy_id: str) -> tuple[bool, dict]:
        """(enabled, accepted params) from the nightly / weekly review.

        A missing row means "never reviewed" — enabled, default params. A DB
        that is unavailable must not block trading decisions either.

        A rule that has spent its bankroll (`services/stake`) is off whatever
        the switch says: it has nothing left to stake, so it is not asked.
        """
        try:
            from ..db import get_session
            from ..db.models import StrategyState

            session = get_session()
            try:
                row = session.get(StrategyState, strategy_id)
                if row is None:
                    return True, {}
                tuned: dict = {}
                if row.params_json:
                    try:
                        loaded = json.loads(row.params_json)
                        if isinstance(loaded, dict):
                            tuned = loaded
                    except ValueError:
                        pass
                return bool(row.enabled) and not stake.is_dead(row), tuned
            finally:
                session.close()
        except Exception:  # noqa: BLE001 — state is advisory; defaults still apply
            return True, {}

    @staticmethod
    def _members(family: str) -> list[tuple[str, dict]]:
        """The rules a family may put up: its own member, plus funded challengers.

        A family declares one registered rule. The only way a second joins it is
        by being paid for: a rule that doubled its bankroll funds a challenger of
        its own family (`breakout#2`, see `services.stake.fund_challenger`). The
        challenger starts from the parent's default parameters and picks its own
        accepted tune up from `params_json` like every other rule.
        """
        members = list(_FAMILIES[family])
        bases = {strategy_id for strategy_id, _ in members}
        try:
            from ..db.models import StrategyState

            session = stake.open_session()
            if session is None:
                return members
            try:
                names = [row.name for row in session.query(StrategyState).all()]
            finally:
                session.close()
            for name in sorted(names):
                base, marker, _ = (name or "").partition("#")
                if not marker or base not in bases:
                    continue
                spec = registry.get_strategy(base)
                members.append((name, dict(spec["default_params"])))
        except Exception:  # noqa: BLE001 — a family stands without its challengers
            logger.warning("could not read the funded challengers for %s", family, exc_info=True)
        return members

    @staticmethod
    def _bankroll(strategy_id: str) -> float:
        """What the rule has left to stake, or the starting bankroll if unknown.

        Only used to order a family's members: the better-funded rule is asked
        first, so the champion defends its place and the challenger is asked only
        when the champion cannot pass the gate.
        """
        try:
            from ..db.models import StrategyState

            session = stake.open_session()
            if session is None:
                return stake.STAKE_START_R
            try:
                row = session.get(StrategyState, strategy_id)
                if row is None or row.stake_r is None:
                    return stake.STAKE_START_R
                return float(row.stake_r)
            finally:
                session.close()
        except Exception:  # noqa: BLE001 — ordering is a nicety, not a gate
            return stake.STAKE_START_R

    @staticmethod
    def _instrument(symbol: str, holding_days: int) -> str:
        """How this idea may be expressed: in shares, or in a long option.

        The strategy names the idea and grants the *permission*; it never names
        a strike or an expiry — the selector does, and the risk gate sizes it.
        A proposal that opts in and finds no qualifying contract is still
        tradable in its underlying (DecisionAgent falls back and says why), so
        this is a preference, not a commitment.

        Three things keep the permission honest:

        * the deployment flag has to be on. With options off no proposal asks
          for one, so the loop is what it was before options existed;
        * crypto pairs have no listed chain;
        * the holding period has to sit inside the selector's expiry window. An
          idea that resolves faster than the shortest contract it would buy is
          a share trade — the contract would arrive already burning theta — and
          one that outlives the longest contract would be closed by the expiry
          deadline rather than by its own exit rule. The selector is given this
          same holding period (`target_dte`) and buys the expiry nearest it,
          preferring a contract that outlives the hold, so the deadline is only
          binding when nothing at or beyond the target quotes and fits; this
          check refuses the ideas where it would be certain.

        The right is left unset: DecisionAgent mirrors the thesis direction
        (a buy idea becomes a call) unless a strategy has a reason to ask for
        the other side.
        """
        if not bool(getattr(get_settings(), "options_enabled", False)):
            return "equity"
        if "/" in symbol:
            return "equity"
        if not (DEFAULT_OPTION_DTE_MIN <= holding_days <= DEFAULT_OPTION_DTE_MAX):
            return "equity"
        return "option"

    def propose(self, report: AnalystReport, candidate: WatchCandidate) -> StrategyProposal:
        family = self._family(
            report, universe.returns_series(candidate.symbol).to_numpy(), candidate.symbol
        )
        candidates = self._members(family)

        close = universe.real_close_series(candidate.symbol)
        if close is None or len(close) < MIN_BARS:
            return self._refuse(
                candidate, candidates, f"no real price history for {candidate.symbol} — not gated"
            )

        benchmark = universe.benchmark_close()
        reasons: list[str] = []
        usable: list[tuple[str, dict]] = []
        for strategy_id, params in candidates:
            enabled, tuned = self._state(strategy_id)
            if not enabled:
                reasons.append(f"{strategy_id} disabled by nightly review")
                continue
            usable.append((strategy_id, {**params, **tuned}))

        if not usable:
            return self._refuse(candidate, candidates, "; ".join(reasons))

        if len(usable) > 1:
            # Champion first: the family's best-funded rule is asked first, and
            # a challenger is only put to the gate when the champion fails it —
            # so the trial count stays honest and the funded rule defends its
            # place on the same evidence the challenger would be judged on.
            usable.sort(key=lambda item: self._bankroll(item[0]), reverse=True)

        for strategy_id, params in usable:
            result = self.gate.evaluate(
                strategy_id,
                params,
                close,
                benchmark,
                n_candidates=len(usable),
                symbol=candidate.symbol,
                source="real",
            )
            if result.passed:
                # The shot is what the bankroll's patience clock counts: this
                # rule was asked and cleared the gate, so the session can be
                # booked against it (`services/stake.settle`).
                stake.record_shot(strategy_id)
                confidence = round(min(0.9, 0.4 + 0.1 * result.sharpe), 3)
                holding_days = _HOLDING_DAYS.get(
                    strategy_id,
                    30 if "momentum" in strategy_id or "breakout" in strategy_id else 10,
                )
                return StrategyProposal(
                    strategy_id=strategy_id,
                    symbol=candidate.symbol,
                    sector=candidate.sector,
                    side=Side.BUY,
                    entry_rule=_ENTRY_RULES.get(registry.base_id(strategy_id), ""),
                    exit_rule="time stop or 2x ATR trailing",
                    params=params,
                    expected_holding_days=holding_days,
                    confidence=confidence,
                    backtest_passed=True,
                    instrument=self._instrument(candidate.symbol, holding_days),
                    rationale=(
                        f"passed gate: Sharpe {result.sharpe} "
                        f"(deflated {result.deflated_sharpe}, P {result.dsr:.0%}), {family} regime"
                    ),
                )
            reasons.append(f"{strategy_id} → {', '.join(result.reasons) or 'failed'}")

        # Nothing in this family passed — log and discard.
        return self._refuse(candidate, candidates, "backtest gate failed: " + "; ".join(reasons))

    @staticmethod
    def _refuse(
        candidate: WatchCandidate,
        candidates: list[tuple[str, dict]],
        rationale: str,
    ) -> StrategyProposal:
        fallback_id, fallback_params = candidates[0]
        return StrategyProposal(
            strategy_id=fallback_id,
            symbol=candidate.symbol,
            sector=candidate.sector,
            side=Side.BUY,
            entry_rule=_ENTRY_RULES.get(registry.base_id(fallback_id), ""),
            exit_rule="time stop or 2x ATR trailing",
            params=fallback_params,
            expected_holding_days=30,
            confidence=0.0,
            backtest_passed=False,
            rationale=rationale,
        )

    def propose_basket(self, report: AnalystReport) -> list[StrategyProposal]:  # noqa: ARG002
        """Gated long legs for the multi-symbol strategies.

        Each panel strategy is gated ONCE on its whole basket — the same
        `evaluate_panel` the weekly review uses, with one trial charged. A
        strategy that passes contributes its current target book as legs: one
        per name with a positive target, sized `weight / gross` so the entire
        basket risks about one normal position rather than one per leg.
        Shorting is unavailable in execution, so short legs are dropped rather
        than quietly turned into longs.
        """
        from ..services import universe as uni
        from ..services.backtest.service import BASKETS

        sectors = dict(uni.TRADABLE)
        benchmark = universe.benchmark_close()
        legs: list[StrategyProposal] = []

        for strategy_id, spec in registry.STRATEGIES.items():
            if not (spec.get("panel") and spec.get("live")):
                continue
            enabled, tuned = self._state(strategy_id)
            if not enabled:
                continue

            basket = "CRYPTO" if spec.get("asset_class") == "crypto" else "UNIVERSE"
            closes = {}
            for symbol in BASKETS[basket]:
                series = universe.real_close_series(symbol)
                if series is not None and len(series) >= MIN_BARS:
                    closes[symbol] = series
            if len(closes) < 2:
                continue

            params = {**spec["default_params"], **tuned}
            result = self.gate.evaluate_panel(
                strategy_id, params, closes, benchmark, n_candidates=1, source="real"
            )
            if not result.passed:
                continue
            stake.record_shot(strategy_id)

            weights = spec["panel_func"](closes, params)
            if weights.empty:
                continue
            # A target book only changes on rebalance bars (the engine forward-
            # fills it for the same reason), so the standing book is the last
            # non-null row, not necessarily today's.
            last = weights.ffill().iloc[-1]
            longs = last[last > 0]
            gross = float(last.abs().sum())
            if gross <= 0 or longs.empty:
                continue  # in cash today

            confidence = round(min(0.9, 0.4 + 0.1 * result.sharpe), 3)
            for symbol, weight in longs.items():
                legs.append(
                    StrategyProposal(
                        strategy_id=strategy_id,
                        symbol=symbol,
                        sector=sectors.get(symbol, "Other"),
                        side=Side.BUY,
                        entry_rule=_ENTRY_RULES.get(strategy_id, ""),
                        exit_rule="time stop or 2x ATR trailing",
                        params=params,
                        expected_holding_days=_HOLDING_DAYS.get(strategy_id, 20),
                        confidence=confidence,
                        backtest_passed=True,
                        target_weight=round(float(weight) / gross, 4),
                        rationale=(
                            f"basket leg: {strategy_id} passed gate on {len(closes)}-name {basket} "
                            f"(Sharpe {result.sharpe}, deflated {result.deflated_sharpe})"
                        ),
                    )
                )
        return legs