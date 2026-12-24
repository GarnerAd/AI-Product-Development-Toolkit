"""SQLAlchemy engine + session management (SQLite by default)."""
from __future__ import annotations

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

from ..config import get_settings

Base = declarative_base()

_engine = None
_Session = None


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