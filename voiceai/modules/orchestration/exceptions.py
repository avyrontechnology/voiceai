"""Guard helpers: raise the module's errors with one call (AGENTS.md rule 1c)."""

from __future__ import annotations

from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.errors import RouteNotFoundError
from voiceai.modules.orchestration.models import AgentRoute

__all__ = ["ensure_route_found"]


def ensure_route_found(route: AgentRoute | None, route_id: str) -> AgentRoute:
    """Return the route, or raise the no-oracle 404.

    Args:
        route: The stored row, or `None` when the tenant-scoped read found
            nothing (unknown, foreign, or soft-deleted).
        route_id: The addressed route (echoed — ids are not secrets).

    Returns:
        The route, narrowed to non-`None`.

    Raises:
        RouteNotFoundError: When no row resolved.
    """
    if route is None:
        raise RouteNotFoundError(C.ROUTE_UNKNOWN_MESSAGE, details={"route_id": route_id})
    return route
