"""OrchestrationService units over the real repository on an in-memory database.

No container, no network (lead_lists/test_service.py precedent): the
repository is the real `OrchestrationRepository` over `InMemoryRepository`,
so the natural-key pin and the per-parent scan run for real. No tenant
filter above the driver — each test is single-tenant.
"""

from __future__ import annotations

import pytest

from voiceai.common.pagination import PaginationParams
from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules.orchestration.errors import RouteConflictError, RouteInvalidError, RouteNotFoundError
from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute
from voiceai.modules.orchestration.repository import OrchestrationRepository
from voiceai.modules.orchestration.service import OrchestrationService

USER_ID = "u-1"
PARENT_ID = "agent-parent"
CHILD_ID = "agent-child"
UNKNOWN_ROUTE_ID = "route_00000000"


class _FakeDefinitions:
    """`get_agent` double: resolves exactly the ids in `known`."""

    def __init__(self, known: set[str]) -> None:
        self.known = known

    async def get_agent(self, agent_id: str) -> dict[str, str] | None:
        return {"agent_id": agent_id} if agent_id in self.known else None


def _service(definitions: _FakeDefinitions | None = None) -> OrchestrationService:
    db = InMemoryDatabase()
    repository = OrchestrationRepository(
        InMemoryRepository(db, Collections.AGENT_ROUTES, AgentRoute),
        InMemoryRepository(db, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog),
    )
    return OrchestrationService(repository, definitions)


async def test_create_route_persists_and_lists_it() -> None:
    service = _service()
    created = await service.create_route(PARENT_ID, CHILD_ID, "billing specialist")
    routes = await service.list_routes(PARENT_ID)
    assert [route.route_id for route in routes] == [created.route_id]
    assert routes[0].routing_description_override == "billing specialist"


async def test_create_route_rejects_self_reference() -> None:
    service = _service()
    with pytest.raises(RouteInvalidError):
        await service.create_route(PARENT_ID, PARENT_ID, None)


async def test_create_route_rejects_an_unknown_child_when_definitions_are_wired() -> None:
    service = _service(_FakeDefinitions(known=set()))
    with pytest.raises(RouteInvalidError):
        await service.create_route(PARENT_ID, CHILD_ID, None)


async def test_create_route_allows_an_unknown_child_when_definitions_are_unwired() -> None:
    service = _service(definitions=None)
    created = await service.create_route(PARENT_ID, CHILD_ID, None)
    assert created.child_agent_id == CHILD_ID


async def test_create_route_rejects_a_duplicate_pair() -> None:
    service = _service()
    await service.create_route(PARENT_ID, CHILD_ID, None)
    with pytest.raises(RouteConflictError):
        await service.create_route(PARENT_ID, CHILD_ID, None)


async def test_active_routes_for_excludes_inactive_rows() -> None:
    service = _service()
    route = await service.create_route(PARENT_ID, CHILD_ID, None)
    route.is_active = False
    await service._repository.save_route(route)  # noqa: SLF001 -- direct store write for the test setup only
    assert await service.active_routes_for(PARENT_ID) == []


async def test_active_routes_for_is_empty_for_an_agent_with_no_routes() -> None:
    service = _service()
    assert await service.active_routes_for(PARENT_ID) == []


async def test_delete_route_removes_it() -> None:
    service = _service()
    created = await service.create_route(PARENT_ID, CHILD_ID, None)
    await service.delete_route(PARENT_ID, created.route_id, user_id=USER_ID)
    assert await service.list_routes(PARENT_ID) == []


async def test_delete_route_rejects_an_unknown_id() -> None:
    service = _service()
    with pytest.raises(RouteNotFoundError):
        await service.delete_route(PARENT_ID, UNKNOWN_ROUTE_ID, user_id=USER_ID)


async def test_delete_route_rejects_a_route_owned_by_a_different_parent() -> None:
    """Confused-deputy guard: the route exists, just not under this parent — same 404 as unknown."""
    service = _service()
    created = await service.create_route(PARENT_ID, CHILD_ID, None)
    with pytest.raises(RouteNotFoundError):
        await service.delete_route("some-other-agent", created.route_id, user_id=USER_ID)


async def test_record_invocation_persists_a_row() -> None:
    db = InMemoryDatabase()
    logs = InMemoryRepository(db, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog)
    repository = OrchestrationRepository(InMemoryRepository(db, Collections.AGENT_ROUTES, AgentRoute), logs)
    service = OrchestrationService(repository)

    await service.record_invocation(
        session_id="ses_1",
        parent_agent_id=PARENT_ID,
        sub_agent_id=CHILD_ID,
        status="success",
        duration_ms=42,
        findings_summary="the answer",
    )

    page = await logs.list(PaginationParams(page=1, page_size=10))
    assert [row.sub_agent_id for row in page.items] == [CHILD_ID]
    assert page.items[0].findings_summary == "the answer"


async def test_record_invocation_never_raises_when_the_store_write_fails() -> None:
    """Fire-and-forget per `auth/service.py`'s precedent: a store failure never surfaces."""

    class _ExplodingRepository(OrchestrationRepository):
        async def save_log(self, log: AgentInvocationLog) -> AgentInvocationLog:
            raise RuntimeError("store is down")

    service = OrchestrationService(_ExplodingRepository(routes=None, logs=None))  # type: ignore[arg-type]
    await service.record_invocation(
        session_id="ses_1",
        parent_agent_id=PARENT_ID,
        sub_agent_id=CHILD_ID,
        status="failed",
        duration_ms=1,
        findings_summary=None,
    )
