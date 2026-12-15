"""Orchestration mapping helpers: models into wire shapes (AGENTS.md rule 1g).

Small formatting/mapping functions; the service orchestrates, these translate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from voiceai.modules.orchestration.models import AgentRoute
from voiceai.modules.orchestration.schemas import AgentRouteView

__all__ = ["wire_route", "wire_route_list"]


def wire_route(route: AgentRoute) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one route for a response."""
    return AgentRouteView.model_validate(route).model_dump(mode="json")


def wire_route_list(routes: Sequence[AgentRoute]) -> list[dict[str, Any]]:  # why: wire payloads are JSON-shaped
    """Shape every route for the listing endpoint, in input order."""
    return [wire_route(route) for route in routes]
