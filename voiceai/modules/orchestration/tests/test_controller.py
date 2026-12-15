"""orchestration endpoints over the real app factory (Feature 5, Obotaai/Makunai parity).

Deliberately no `from __future__ import annotations` precedent carried over
from `lead_lists`/`widget` (see their test files) — this one overrides the
container's `orchestration_service` with a hand-built instance over an
in-memory database, same as `widget/tests/test_controller.py`.
"""

from __future__ import annotations

from typing import Any

from dependency_injector import providers
from httpx import ASGITransport, AsyncClient

from voiceai.common.tenancy import TenantContext
from voiceai.core.app_factory import create_app
from voiceai.core.container import build_container
from voiceai.core.db import InMemoryDatabase
from voiceai.core.environment import Environment
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules import orchestration as orchestration_module
from voiceai.modules.auth import InvalidCredentialsError, Principal
from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute
from voiceai.modules.orchestration.repository import OrchestrationRepository
from voiceai.modules.orchestration.service import OrchestrationService

BASE = "http://orchestration.test"
PREFIX = "/api/v1"
TENANT = "acme"
PARENT_ID = "agt-parent"
CHILD_ID = "agt-child"
OTHER_PARENT_ID = "agt-other"
UNKNOWN_CHILD_ID = "agt-unknown"


class FakeDefinitions:
    """In-memory definitions double; missing ids read as missing (scoped-port semantics)."""

    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self.records = dict(records)

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        return self.records.get(agent_id)


class _Auth:
    """AuthService double scripting one principal (or anonymous) for the whole request."""

    def __init__(self, principal: Principal | None) -> None:
        self._principal = principal

    async def resolve_request_identity(
        self, session_token: str | None, authorization: str | None, request_id: str
    ) -> tuple[TenantContext | None, Principal | None]:
        if self._principal is None:
            return None, None
        context = TenantContext(
            tenant_id=self._principal.tenant_id,
            request_id=request_id,
            principal_id=self._principal.user_id,
            scopes=frozenset(self._principal.effective_scopes()),
        )
        return context, self._principal

    async def authenticate(self, session_token: str | None, authorization: str | None) -> Principal:
        if self._principal is None:
            raise InvalidCredentialsError("Authentication required")
        return self._principal

    async def resolve_caller(self, session_token: str | None, authorization: str | None) -> Principal | None:
        return self._principal

    async def owns_bearer_jwt_signature(self, authorization: str | None) -> bool:
        return False


def _principal(role: str = "owner") -> Principal:
    return Principal(user_id="u-1", email="u@example.com", org_id=TENANT, tenant_id=TENANT, role=role)


def _orchestration_service(db: InMemoryDatabase) -> OrchestrationService:
    repository = OrchestrationRepository(
        InMemoryRepository(db, Collections.AGENT_ROUTES, AgentRoute),
        InMemoryRepository(db, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog),
    )
    definitions = FakeDefinitions({CHILD_ID: {"agent_name": "Billing"}})
    return OrchestrationService(repository, definitions)


async def _client(role: str | None = "owner") -> AsyncClient:
    """Factory app serving orchestration; `role=None` is anonymous."""
    db = InMemoryDatabase()
    env = Environment()
    container = build_container(env)
    container.orchestration_service.override(providers.Object(_orchestration_service(db)))
    container.auth_service.override(providers.Object(_Auth(None if role is None else _principal(role))))
    container.wire(modules=["voiceai.modules.orchestration.controller"])
    app = create_app(env=env, container=container, modules=[orchestration_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE)


async def test_create_list_delete_round_trip() -> None:
    client = await _client()

    created = await client.post(f"{PREFIX}/agents/{PARENT_ID}/routes", json={"child_agent_id": CHILD_ID})
    assert created.status_code == 201, created.text
    route_id = created.json()["data"]["route_id"]

    listed = await client.get(f"{PREFIX}/agents/{PARENT_ID}/routes")
    assert listed.status_code == 200
    assert [row["route_id"] for row in listed.json()["data"]] == [route_id]

    deleted = await client.delete(f"{PREFIX}/agents/{PARENT_ID}/routes/{route_id}")
    assert deleted.status_code == 200

    listed_after = await client.get(f"{PREFIX}/agents/{PARENT_ID}/routes")
    assert listed_after.json()["data"] == []


async def test_create_rejects_an_unknown_child_agent() -> None:
    client = await _client()

    response = await client.post(f"{PREFIX}/agents/{PARENT_ID}/routes", json={"child_agent_id": UNKNOWN_CHILD_ID})

    assert response.status_code == 400


async def test_create_rejects_self_reference() -> None:
    client = await _client()

    response = await client.post(f"{PREFIX}/agents/{PARENT_ID}/routes", json={"child_agent_id": PARENT_ID})

    assert response.status_code == 400


async def test_delete_rejects_a_route_addressed_under_the_wrong_parent() -> None:
    client = await _client()
    created = await client.post(f"{PREFIX}/agents/{PARENT_ID}/routes", json={"child_agent_id": CHILD_ID})
    route_id = created.json()["data"]["route_id"]

    response = await client.delete(f"{PREFIX}/agents/{OTHER_PARENT_ID}/routes/{route_id}")

    assert response.status_code == 404


async def test_anonymous_callers_answer_401() -> None:
    client = await _client(role=None)

    response = await client.get(f"{PREFIX}/agents/{PARENT_ID}/routes")

    assert response.status_code == 401
    assert response.json()["ok"] is False
