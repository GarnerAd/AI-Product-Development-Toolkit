"""FastAPI dependency injection.

Central place for shared dependencies (settings, db session, broker, etc.).
Later phases expand this with `get_db`, `get_broker`, and `get_orchestrator`.
"""
from __future__ import annotations

from ..config import Settings, get_settings


def get_settings_dep() -> Settings:
    """Dependency that yields the cached application settings."""
    return get_settings()