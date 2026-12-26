"""SQLAlchemy engine + session management (SQLite by default)."""
from __future__ import annotations

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

from ..config import get_settings

Base = declarative_base()

_engine = None
_Session = None

# SQLite's default is a 5-second busy timeout on a rollback-journal database, in
# which a writer blocks every reader and vice versa. The backend has two writers
# that do not know about each other — the scheduler thread writing the audit
# trail and the API thread serving the dashboard — so a long cycle plus a page
# refresh was enough to raise `database is locked` (eleven 500s in the log, and
# one reproduced live: `database is locked (5)` at 23:16:02 during a loop-tick
# write). WAL lets readers and one writer work at the same time, and a longer
# busy timeout absorbs the remaining waits instead of failing the request.
BUSY_TIMEOUT_MS = 8000


def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Set WAL + a generous busy timeout on every new SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        # A no-op that returns "memory" for an in-memory database, which is what
        # the tests use — harmless there, and what makes the file database
        # survive concurrent reads.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        # Safe under WAL: a commit survives the process dying, at the cost of
        # possibly losing the last transaction on a power cut rather than a
        # fsync on every commit.
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def _add_missing_columns(engine) -> None:
    """Additive-only schema sync: add new columns to tables that already exist.

    `create_all` never alters an existing table, so a column added to a model
    would otherwise be missing from the live SQLite file until it was deleted.
    Only adds columns; never drops or retypes.
    """
    inspector = inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        try:
            existing = {col["name"] for col in inspector.get_columns(table_name)}
        except Exception:  # noqa: BLE001 — table absent means create_all made it
            continue
        for column in table.columns:
            if column.name in existing:
                continue
            ddl = (
                f"ALTER TABLE {table_name} ADD COLUMN {column.name} "
                f"{column.type.compile(engine.dialect)}"
            )
            with engine.begin() as conn:
                conn.execute(text(ddl))


def init_db(url: str | None = None) -> None:
    """Initialise the engine and create tables. Lazy-imports models to avoid
    circular imports. Pass `sqlite://` for a single in-memory connection (tests).
    """
    global _engine, _Session
    url = url or get_settings().database_url
    kwargs: dict = {}
    if url == "sqlite://":
        kwargs = {"connect_args": {"check_same_thread": False}, "poolclass": StaticPool}
    elif url.startswith("sqlite"):
        kwargs = {"connect_args": {"check_same_thread": False}}
    _engine = create_engine(url, future=True, **kwargs)
    if url.startswith("sqlite"):
        event.listen(_engine, "connect", _sqlite_pragmas)
    _Session = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)

    from . import models  # noqa: F401 — registers tables on Base

    Base.metadata.create_all(_engine)
    _add_missing_columns(_engine)


def get_session():
    """Return a new session, initialising the DB on first use."""
    if _Session is None:
        init_db()
    return _Session()


def reset_db() -> None:
    """Drop + recreate all tables (test helper)."""
    if _engine is None:
        init_db()
    Base.metadata.drop_all(_engine)
    Base.metadata.create_all(_engine)