"""Widget endpoints over the real app factory (spec 0038 Phase E).

Two routers, two tests of trust: the admin router rides the normal
`platform:read`/`platform:write` scope gate (tools/lead_lists precedent —
`_Auth` double scripts one principal for the whole request); the public
router authenticates on a bare `X-Widget-Secret` header alone, with no
principal in play at all, and is pinned here on its confused-deputy guard
and on `_ScopedCORSMiddleware`'s path split (`app_factory.py`): a wide-open,
non-credentialed preflight for the public prefix, the ordinary credentialed
(or absent) policy for everything else.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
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
from voiceai.database.scoped import TenantScopedRepository
from voiceai.modules import widget as widget_module
from voiceai.modules.auth import InvalidCredentialsError, Principal
from voiceai.modules.widget.models import AgentWidgetSecret
from voiceai.modules.widget.repository import WidgetSecretsRepository
from voiceai.modules.widget.service import WidgetService

BASE = "http://widget.test"
PREFIX = "/api/v1"
TENANT = "acme"
AGENT_ID = "agt-1"
OTHER_AGENT_ID = "agt-2"
UNKNOWN_AGENT_ID = "agt-unknown"
REPLY_TEXT = "Hello from the fake widget brain."
WIDGET_PATH = f"{PREFIX}/widget/secrets/{AGENT_ID}"
PUBLIC_PATH = f"{PREFIX}/public/widget/chat/{AGENT_ID}"


class FakeDefinitions:
    """In-memory definitions double; missing ids read as missing (scoped-port semantics)."""

    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self.records = dict(records)

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        return self.records.get(agent_id)


class FakeChatService:
    """`ChatService` double: streams one canned token, recording each call's tenant/agent."""

    def __init__(self, text: str = REPLY_TEXT) -> None:
        self.text = text
        self.calls: list[dict[str, Any]] = []

    async def post_message(
        self, *, session_id: str | None, agent_id: str, tenant_id: str, user_id: str | None, email: str | None, content: str
    ) -> tuple[str, AsyncIterator[dict[str, Any]]]:
        self.calls.append({"session_id": session_id, "agent_id": agent_id, "tenant_id": tenant_id, "content": content})

        async def _events() -> AsyncIterator[dict[str, Any]]:
            yield {"type": "token", "text": self.text}

        return "ses-public-1", _events()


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
        """ConsolePrincipalResolver's local-fallback seam (non-raising, unlike `authenticate`)."""
        return self._principal

    async def owns_bearer_jwt_signature(self, authorization: str | None) -> bool:
        """This double never models local JWT signing — always "not ours"."""
        return False


def _principal(role: str) -> Principal:
    return Principal(user_id="u-1", email="u@example.com", org_id=TENANT, tenant_id=TENANT, role=role)


def _widget_service(db: InMemoryDatabase) -> WidgetService:
    records = {AGENT_ID: {"agent_name": "Chat", "channels": ["chat"], "tasks": []}, OTHER_AGENT_ID: {}}
    unscoped = InMemoryRepository(db, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret)
    scoped = TenantScopedRepository(
        InMemoryRepository(db, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret), TENANT, Collections.AGENT_WIDGET_SECRETS
    )
    return WidgetService(WidgetSecretsRepository(scoped, unscoped), definitions=FakeDefinitions(records))


async def _client(
    role: str | None = "owner", *, chat: FakeChatService | None = None
) -> tuple[AsyncClient, WidgetService, FakeChatService]:
    """Factory app serving the widget module; `role=None` is anonymous (admin routes only)."""
    db = InMemoryDatabase()
    service = _widget_service(db)
    chat_service = chat or FakeChatService()
    env = Environment()
    container = build_container(env)
    container.widget_service.override(providers.Object(service))
    container.chat_service.override(providers.Object(chat_service))
    container.auth_service.override(providers.Object(_Auth(None if role is None else _principal(role))))
    container.wire(modules=["voiceai.modules.widget.controller"])
    app = create_app(env=env, container=container, modules=[widget_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE), service, chat_service


async def test_issue_rotate_status_revoke_round_trip() -> None:
    client, _service, _chat = await _client()

    issued = await client.post(WIDGET_PATH)
    assert issued.status_code == 201, issued.text
    first_secret = issued.json()["data"]["secret"]
    assert "#agent=" in issued.json()["data"]["iframe_snippet"]

    status = await client.get(WIDGET_PATH)
    assert status.status_code == 200
    assert status.json()["data"]["enabled"] is True

    rotated = await client.post(f"{WIDGET_PATH}/rotate")
    assert rotated.status_code == 200, rotated.text
    second_secret = rotated.json()["data"]["secret"]
    assert second_secret != first_secret

    revoked = await client.delete(WIDGET_PATH)
    assert revoked.status_code == 200
    assert revoked.json()["data"]["revoked"] is True

    after = await client.get(WIDGET_PATH)
    assert after.json()["data"]["enabled"] is False


async def test_issue_twice_conflicts() -> None:
    client, _service, _chat = await _client()

    await client.post(WIDGET_PATH)
    conflict = await client.post(WIDGET_PATH)

    assert conflict.status_code == 400
    assert conflict.json()["ok"] is False


async def test_unknown_agent_issue_is_404() -> None:
    client, _service, _chat = await _client()

    response = await client.post(f"{PREFIX}/widget/secrets/{UNKNOWN_AGENT_ID}")

    assert response.status_code == 404


async def test_viewer_role_cannot_write() -> None:
    """`viewer` holds `platform:read` only; issuing a secret is a write."""
    client, _service, _chat = await _client(role="viewer")

    response = await client.post(WIDGET_PATH)

    assert response.status_code == 403


async def test_anonymous_admin_call_is_401() -> None:
    client, _service, _chat = await _client(role=None)

    response = await client.get(WIDGET_PATH)

    assert response.status_code == 401


async def test_public_chat_with_a_valid_secret_streams_the_reply() -> None:
    client, service, chat = await _client()
    _row, secret = await service.issue_secret(AGENT_ID)

    response = await client.post(PUBLIC_PATH, json={"message": "hi"}, headers={"X-Widget-Secret": secret})

    assert response.status_code == 200
    assert REPLY_TEXT in response.text
    assert chat.calls == [{"session_id": None, "agent_id": AGENT_ID, "tenant_id": TENANT, "content": "hi"}]


async def test_public_chat_without_a_secret_is_401() -> None:
    client, _service, chat = await _client()

    response = await client.post(PUBLIC_PATH, json={"message": "hi"})

    assert response.status_code == 401
    assert chat.calls == []


async def test_public_chat_with_a_revoked_secret_is_401() -> None:
    client, service, _chat = await _client()
    _row, secret = await service.issue_secret(AGENT_ID)
    await service.revoke_secret(AGENT_ID)

    response = await client.post(PUBLIC_PATH, json={"message": "hi"}, headers={"X-Widget-Secret": secret})

    assert response.status_code == 401


async def test_public_chat_confused_deputy_guard() -> None:
    """A secret minted for one agent cannot be used to chat with another via the path param."""
    client, service, chat = await _client()
    _row, secret = await service.issue_secret(AGENT_ID)

    response = await client.post(
        f"{PREFIX}/public/widget/chat/{OTHER_AGENT_ID}", json={"message": "hi"}, headers={"X-Widget-Secret": secret}
    )

    assert response.status_code == 401
    assert chat.calls == []


async def test_public_prefix_gets_wide_open_non_credentialed_cors() -> None:
    client, _service, _chat = await _client()

    preflight = await client.request(
        "OPTIONS",
        PUBLIC_PATH,
        headers={"Origin": "https://anyone.example", "Access-Control-Request-Method": "POST"},
    )

    assert preflight.headers.get("access-control-allow-origin") == "*"
    assert "access-control-allow-credentials" not in preflight.headers


async def test_admin_prefix_does_not_get_the_public_cors_policy() -> None:
    """With no `ALLOWED_ORIGINS` configured, the admin prefix installs no CORS at all."""
    client, _service, _chat = await _client()

    preflight = await client.request(
        "OPTIONS",
        WIDGET_PATH,
        headers={"Origin": "https://anyone.example", "Access-Control-Request-Method": "POST"},
    )

    assert "access-control-allow-origin" not in preflight.headers
