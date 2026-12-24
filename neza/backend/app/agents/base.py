"""Base agent.

Every agent subclasses `BaseAgent` and declares its `role`. The class carries
metadata only — each concrete agent exposes its own typed methods so the
orchestrator can call heterogeneous interfaces with static type safety.
"""
from __future__ import annotations

from typing import ClassVar

from ..schemas.agent import AgentRole


class BaseAgent:
    role: ClassVar[AgentRole]

    def __init__(self, name: str | None = None) -> None:
        self.name = name or self.__class__.__name__

    def __repr__(self) -> str:
        return f"<{self.name} ({self.role.value})>"