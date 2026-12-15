"""Orchestration persistence over the `agent_routes` + `agent_invocation_logs` collections.

Tenant-scoped rows: both natural keys (`route_id`, `log_id`) are pinned to
the documents' `id` on write, exactly like `ChatSessionsRepository`.
"""

from __future__ import annotations

from collections.abc import Sequence

from voiceai.database.repository import BaseRepository, walk_pages
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute

__all__ = ["OrchestrationRepository"]


class OrchestrationRepository:
    """`AgentRoute` + `AgentInvocationLog` storage: natural-key reads plus per-parent scans.

    Args:
        routes: The `agent_routes` collection behind `BaseRepository`
            (tenant-scoped view — the container binds the request tenant,
            never the caller).
        logs: The `agent_invocation_logs` collection, same scoping.
    """

    def __init__(self, routes: BaseRepository[AgentRoute], logs: BaseRepository[AgentInvocationLog]) -> None:
        self._routes = routes
        self._logs = logs

    async def save_route(self, route: AgentRoute) -> AgentRoute:
        """Insert or replace one route, pinned to its natural key."""
        route.id = route.route_id
        return await self._routes.insert(route)

    async def get_route(self, route_id: str) -> AgentRoute | None:
        """Return the active route for a natural key, or `None`."""
        return await self._routes.get(route_id)

    async def list_routes_for_parent(self, parent_agent_id: str) -> Sequence[AgentRoute]:
        """Return every active route declared for one parent agent, oldest first."""
        return [row async for row in walk_pages(self._routes, {C.PARENT_AGENT_ID_FIELD: parent_agent_id})]

    async def find_route(self, parent_agent_id: str, child_agent_id: str) -> AgentRoute | None:
        """Return the existing active route for this exact (parent, child) pair, if any."""
        async for row in walk_pages(
            self._routes,
            {C.PARENT_AGENT_ID_FIELD: parent_agent_id, C.CHILD_AGENT_ID_FIELD: child_agent_id},
        ):
            return row
        return None

    async def delete_route(self, route_id: str, *, user_id: str | None = None) -> bool:
        """Soft-delete one route."""
        return await self._routes.soft_delete(route_id, user_id=user_id)

    async def save_log(self, log: AgentInvocationLog) -> AgentInvocationLog:
        """Insert one invocation-log row, pinned to its natural key."""
        log.id = log.log_id
        return await self._logs.insert(log)
