"""ORM models: the audit trail for every agent decision and trade."""
from __future__ import annotations

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from .base import Base


class AgentMessage(Base):
    __tablename__ = "agent_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String, index=True)
    ts = Column(DateTime)
    role = Column(String)
    agent_name = Column(String)
    kind = Column(String)      # "input" | "output"
    payload_json = Column(Text)


class Trade(Base):
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String, index=True)
    ts = Column(DateTime)
    symbol = Column(String)
    side = Column(String)
    strategy = Column(String, nullable=True)
    # Fractional: 0.0184 ETH is a real position, and an Integer column would
    # quietly round it to zero on a stricter database than SQLite.
    quantity = Column(Float)
    price = Column(Float)
    stop_loss = Column(Float, nullable=True)
    decision_json = Column(Text)


class SystemFlag(Base):
    """Persistent flags: kill-switch, daily-loss halt, drawdown halt, etc."""

    __tablename__ = "system_flags"

    name = Column(String, primary_key=True)
    value = Column(String)
    set_at = Column(DateTime)


class StrategyState(Base):
    """Per-strategy self-improvement state (enable / disable)."""

    __tablename__ = "strategy_states"

    name = Column(String, primary_key=True)
    enabled = Column(Integer, default=1)
    consecutive_failures = Column(Integer, default=0)
    last_score = Column(Float, nullable=True)
    note = Column(String, nullable=True)
    # Params the weekly walk-forward accepted, as JSON. Before this the tuned
    # parameterisation was thrown away the moment the gate approved it and the
    # agent kept proposing the hardcoded default forever.
    params_json = Column(Text, nullable=True)
    updated_at = Column(DateTime)
    # --- the bankroll, in R (`services/stake`). A rule is funded with a stake,
    # every round trip it closes is folded into it, and the stake decides both
    # the size of the bet and whether the rule may still trade at all. NULL means
    # never settled: the first settlement seeds it from the record it already has.
    stake_r = Column(Float, nullable=True)
    stake_at = Column(DateTime, nullable=True)       # trips closed after this
    dry_sessions = Column(Integer, nullable=True)    # sessions with a shot, no win
    last_shot_at = Column(DateTime, nullable=True)   # last proposal that cleared the gate
    died_at = Column(DateTime, nullable=True)        # None while the rule is alive
    # The rule that paid for this one to exist, for a funded challenger
    # (`breakout#2` was bought by `breakout`); None for a first-generation rule.
    parent = Column(String, nullable=True)


class StrategyTrial(Base):
    """One gate verdict, kept forever — the strategy trial ledger.

    StrategyState remembers only the latest verdict per strategy and overwrites
    it nightly, so a strategy re-tested every night left no trace of what had
    already been tried or why it was rejected. Each row here is a single gate
    evaluation: strategy, parameterisation, scope, last bar date, score and the
    literal rejection reasons. Nothing updates a row; the table is append-only.
    """

    __tablename__ = "strategy_trials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(DateTime, index=True)
    strategy_id = Column(String, index=True)
    params_hash = Column(String, index=True)  # sha1 of canonical JSON params
    params_json = Column(Text)
    scope = Column(String)          # a symbol, or "basket:UNIVERSE" / "basket:CRYPTO"
    n_bars = Column(Integer)
    # ISO date of the last bar. Part of a trial's identity: the same params on
    # a new bar is a new trial, not a repeat of yesterday's.
    data_end = Column(String)
    passed = Column(Integer)
    sharpe = Column(Float)
    deflated_sharpe = Column(Float)
    dsr = Column(Float)
    max_drawdown = Column(Float)
    trades = Column(Integer)
    oos_sharpe = Column(Float)
    source = Column(String)         # real | synthetic
    n_candidates = Column(Integer)
    origin = Column(String)         # nightly | sweep | manual
    reasons_json = Column(Text)


class Workflow(Base):
    """Persisted NODE-screen workflow graph.

    `deployed = 1` marks the workflow the scheduler runs; at most one row is
    deployed at a time so there is a single source of autonomous behaviour.
    """

    __tablename__ = "workflows"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True, index=True)
    symbol = Column(String)
    graph_json = Column(Text)
    deployed = Column(Integer, default=0)
    created_at = Column(DateTime)
    updated_at = Column(DateTime)


# --- Portfolio manager (Phase 12) ---------------------------------------
# A portfolio is a named ledger: positions, FIFO tax lots, transactions and
# cash. The Alpaca paper account is not persisted here — it is materialised
# live by the manager under the reserved "@broker" key.

class Portfolio(Base):
    __tablename__ = "portfolios"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True, index=True)
    currency = Column(String, default="USD")
    created_at = Column(DateTime)


class PortfolioPosition(Base):
    __tablename__ = "portfolio_positions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_id = Column(Integer, index=True)
    symbol = Column(String)
    quantity = Column(Float)
    avg_price = Column(Float)  # blended cost basis


class TaxLot(Base):
    """FIFO tax lots for a position — the unit realises are drawn from."""

    __tablename__ = "tax_lots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_id = Column(Integer, index=True)
    symbol = Column(String)
    quantity = Column(Float)
    cost_price = Column(Float)
    acquired_at = Column(DateTime)


class PortfolioTransaction(Base):
    __tablename__ = "portfolio_transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_id = Column(Integer, index=True)
    ts = Column(DateTime)
    symbol = Column(String)
    side = Column(String)  # "buy" | "sell"
    quantity = Column(Float)
    price = Column(Float)


class CashEntry(Base):
    __tablename__ = "portfolio_cash"

    id = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_id = Column(Integer, index=True)
    amount = Column(Float)  # deposit positive, withdrawal negative
    ts = Column(DateTime)
    note = Column(String, nullable=True)