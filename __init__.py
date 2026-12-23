"""Enterprise Support Desk multi-agent application built with Google ADK."""

from __future__ import annotations

import importlib
from typing import Any

__all__ = ["agent", "app", "root_agent"]


def __getattr__(name: str) -> Any:
    """Lazily expose ADK ``agent``, ``app``, and ``root_agent`` attributes on demand."""
    if name == "agent":
        return importlib.import_module("support_desk_agent.agent")
    if name in {"app", "root_agent"}:
        agent_mod = importlib.import_module("support_desk_agent.agent")
        return getattr(agent_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
