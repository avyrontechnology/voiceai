"""Guard helpers: raise the module's errors with one call (AGENTS.md rule 1c)."""

from __future__ import annotations

from typing import Any

from voiceai.modules.widget import constants as C
from voiceai.modules.widget.errors import WidgetNotFoundError
from voiceai.modules.widget.models import AgentWidgetSecret

__all__ = ["ensure_agent_found", "ensure_secret_found"]


def ensure_agent_found(
    config: dict[str, Any] | None,  # why: the engine seam is raw agent-config dicts
    agent_id: str,
) -> dict[str, Any]:  # why: the engine seam is raw agent-config dicts
    """Return the agent config, or raise the no-oracle 404.

    Args:
        config: The stored agent configuration, or `None` when the scoped
            definitions port has no such row (unknown or foreign).
        agent_id: The addressed agent (echoed — ids are not secrets).

    Raises:
        WidgetNotFoundError: When no row resolved.
    """
    if config is None:
        raise WidgetNotFoundError(C.AGENT_UNKNOWN_MESSAGE, details={"agent_id": agent_id})
    return config


def ensure_secret_found(secret: AgentWidgetSecret | None, agent_id: str) -> AgentWidgetSecret:
    """Return the widget secret row, or raise the no-oracle 404.

    Args:
        secret: The stored row, or `None` when no secret was ever issued.
        agent_id: The addressed agent (echoed — ids are not secrets).

    Raises:
        WidgetNotFoundError: When no row resolved.
    """
    if secret is None:
        raise WidgetNotFoundError(C.SECRET_NOT_FOUND_MESSAGE, details={"agent_id": agent_id})
    return secret
