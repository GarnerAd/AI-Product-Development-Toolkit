"""SQLite has to survive a scheduler writer and an API reader at the same time.

The engine ran on a rollback-journal database with sqlite's 5-second default
busy timeout, so a loop tick writing its audit trail and a dashboard refresh
reading it blocked each other — `database is locked` (5) appeared eleven times
in one log, and once more when it was reproduced by hand during a tick's write.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from app.db import base as db_base
from app.db import init_db


def test_a_file_database_runs_in_wal_with_a_long_busy_timeout(tmp_path: Path) -> None:
    init_db(f"sqlite:///{tmp_path / 'neza.db'}")

    with db_base._engine.connect() as conn:
        journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar()
        busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar()
        synchronous = conn.execute(text("PRAGMA synchronous")).scalar()

    assert str(journal_mode).lower() == "wal"
    assert busy_timeout == db_base.BUSY_TIMEOUT_MS
    assert db_base.BUSY_TIMEOUT_MS > 5000, "the point is to outlast sqlite's default"
    # NORMAL (1) is the setting WAL is designed to run with.
    assert synchronous == 1


def test_an_in_memory_database_still_works(tmp_path: Path) -> None:
    """The tests' `sqlite://` engine must not be broken by the pragmas."""
    init_db("sqlite://")

    with db_base._engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
