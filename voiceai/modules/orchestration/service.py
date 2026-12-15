"""Orchestration runtime: route CRUD plus the audit-only invocation log (Feature 5).

All business logic, no HTTP types. Dispatching an actual delegation is
`SubAgentRunner`'s job (`sub_agent_runner.py`) — this service only manages
the declared routes and records that a delegation ran; it never talks to an
LLM or `ToolExecutor` itself.
"""

from __future__ import annotations

import logging
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.errors import RouteConflictError, RouteInvalidError
from voiceai.modules.orchestration.exceptions import ensure_route_found
from voiceai.modules.orchestration.models import AgentRoute
from voiceai.modules.orchestration.repository import OrchestrationRepository
from voiceai.modules.orchestration.utils import new_invocation_log, new_route

__all__ = ["OrchestrationService"]

logger: logging.Logger = get_logger(C.MODULE_NAME)


class OrchestrationService:
    """Serve agent-route management and best-effort invocation auditing.

    Args:
        repository: The `agent_routes`/`agent_invocation_logs` collections
            (tenant-scoped view — the container binds the request tenant).
        definitions: The agents definition port for child-agent-existence
            checks at route-create time, or `None` — unwired skips the
            check rather than failing closed (routes still work; the
            check is a write-time convenience, not an access-control gate).
    """

    def __init__(self, repository: OrchestrationRepository, definitions: Any | None = None) -> None:
        self._repository = repository
        self._definitions = definitions

    async def create_route(
        self, parent_agent_id: str, child_agent_id: str, routing_description_override: str | None
    ) -> AgentRoute:
        """Declare a new parent -> child delegation route.

        Raises:
            RouteInvalidError: Self-reference, or the child agent is unknown
                (only checked when `definitions` is wired).
            RouteConflictError: A route to this exact pair already exists.
        """
        if parent_agent_id == child_agent_id:
            raise RouteInvalidError(C.ROUTE_SELF_REFERENCE_MESSAGE, details={"agent_id": parent_agent_id})
        if self._definitions is not None and await self._definitions.get_agent(child_agent_id) is None:
            raise RouteInvalidError(
                C.UNKNOWN_SUB_AGENT_MESSAGE,
                details={"child_agent_id": child_agent_id},
            )
        existing = await self._repository.find_route(parent_agent_id, child_agent_id)
        if existing is not None:
            raise RouteConflictError(
                C.ROUTE_ALREADY_EXISTS_MESSAGE,
                details={"parent_agent_id": parent_agent_id, "child_agent_id": child_agent_id},
            )
        route = new_route(parent_agent_id, child_agent_id, routing_description_override)
        saved = await self._repository.save_route(route)
        logger.info("route created parent=%s child=%s", parent_agent_id, child_agent_id)
        return saved

    async def list_routes(self, parent_agent_id: str) -> list[AgentRoute]:
        """List every active route declared for one parent agent, oldest first."""
        return list(await self._repository.list_routes_for_parent(parent_agent_id))

    async def active_routes_for(self, parent_agent_id: str) -> list[AgentRoute]:
        """Active routes only — the exact set a live turn may delegate through."""
        return [route for route in await self.list_routes(parent_agent_id) if route.is_active]

    async def delete_route(self, parent_agent_id: str, route_id: str, *, user_id: str | None = None) -> AgentRoute:
        """Soft-delete one route belonging to `parent_agent_id`.

        Raises:
            RouteNotFoundError: Unknown, foreign, already-deleted, or
                belonging to a different parent agent (confused-deputy
                guard — same no-oracle 404 as any other mismatch).
        """
        route = ensure_route_found(await self._repository.get_route(route_id), route_id)
        if route.parent_agent_id != parent_agent_id:
            ensure_route_found(None, route_id)  # why: raises the same no-oracle 404 as "unknown"
        await self._repository.delete_route(route_id, user_id=user_id)
        logger.info("route deleted route_id=%s", route_id)
        return route

    async def record_invocation(
        self,
        *,
        session_id: str,
        parent_agent_id: str,
        sub_agent_id: str,
        status: str,
        duration_ms: int,
        findings_summary: str | None,
    ) -> None:
        """Write one audit row for a delegation that just ran.

        Fire-and-forget by convention (mirrors `auth/service.py`'s
        last-used-advisory write): awaited inline, but a failure here must
        never surface to, or fail, the parent turn that triggered it.
        """
        log = new_invocation_log(
            session_id=session_id,
            parent_agent_id=parent_agent_id,
            sub_agent_id=sub_agent_id,
            status=status,
            duration_ms=duration_ms,
            findings_summary=findings_summary,
        )
        try:
            await self._repository.save_log(log)
        except Exception:  # noqa: BLE001 - invocation audit is advisory, never fails the parent turn
            logger.warning("could not record invocation log parent=%s sub_agent=%s", parent_agent_id, sub_agent_id)
