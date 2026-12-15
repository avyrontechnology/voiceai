"""lead_lists endpoints over the real app factory (Feature 1, Obotaai/Makunai parity).

Regression pin for a real bug this file caught: `controller.py` carried
`from __future__ import annotations`, which defers every type hint to a
string — `dependency_injector`'s `@inject` resolves `Annotated[X,
Depends(Provide[...])]` markers by inspecting the *live* annotation object,
finds none in a deferred string, and silently leaves the route unpatched
(`@inject is not required here`). Every admin route 500'd with the raw
`Provide` marker reaching the handler instead of a real service/auth
instance — caught only once an HTTP test actually exercised the routes
(tools/widget precedent for the `_Auth` double below).
"""

from __future__ import annotations

from dependency_injector import providers
from httpx import ASGITransport, AsyncClient

from voiceai.common.tenancy import TenantContext
from voiceai.core.app_factory import create_app
from voiceai.core.container import build_container
from voiceai.core.environment import Environment
from voiceai.modules import lead_lists as lead_lists_module
from voiceai.modules.auth import InvalidCredentialsError, Principal

BASE = "http://lead-lists.test"
PREFIX = "/api/v1"
TENANT = "acme"
CSV_TEXT = "Mobile,Full Name\n+911111111111,Asha\n"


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


async def _client(role: str | None = "owner") -> AsyncClient:
    """Factory app serving lead_lists; `role=None` is anonymous."""
    env = Environment()
    container = build_container(env)
    container.auth_service.override(providers.Object(_Auth(None if role is None else _principal(role))))
    app = create_app(env=env, container=container, modules=[lead_lists_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE)


async def test_upload_list_read_delete_round_trip() -> None:
    client = await _client()

    created = await client.post(
        f"{PREFIX}/lead-lists/csv",
        data={"name": "Diwali leads", "field_mapping": '{"Mobile": "phone", "Full Name": "name"}', "duplicate_option": "skip"},
        files={"file": ("leads.csv", CSV_TEXT, "text/csv")},
    )
    assert created.status_code == 201, created.text
    list_id = created.json()["data"]["list_id"]

    listed = await client.get(f"{PREFIX}/lead-lists")
    assert listed.status_code == 200
    assert any(row["list_id"] == list_id for row in listed.json()["data"])

    read = await client.get(f"{PREFIX}/lead-lists/{list_id}")
    assert read.status_code == 200

    leads = await client.get(f"{PREFIX}/lead-lists/{list_id}/leads")
    assert leads.status_code == 200
    assert leads.json()["data"][0]["phone"] == "+911111111111"

    deleted = await client.delete(f"{PREFIX}/lead-lists/{list_id}")
    assert deleted.status_code == 200

    gone = await client.get(f"{PREFIX}/lead-lists/{list_id}")
    assert gone.status_code == 404


async def test_anonymous_callers_answer_401() -> None:
    client = await _client(role=None)

    response = await client.get(f"{PREFIX}/lead-lists")

    assert response.status_code == 401
    assert response.json()["ok"] is False
