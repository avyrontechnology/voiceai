"""Console tenant bridge (spec 0096): a console session's partner UUID is translated to the engine tenant.

Engine data is keyed by tenant ObjectId hex; a console token carries the partner UUID. These tests pin the
translation at the one place it happens (the principal resolver), that it is stable and isolated per partner, that
`me()` still gates on tenant, and that a console-core outage is a 503 rather than a sign-out.
"""

from __future__ import annotations

import pytest

from voiceai.common.errors import DependencyUnavailableError
from voiceai.modules.auth.console_identity import ConsolePrincipalResolver
from voiceai.modules.auth.errors import AuthNotFoundError, InvalidCredentialsError
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.models.tenant import Tenant
from voiceai.modules.auth.tests.test_console_identity import FakeAuthClient, FakeCache
from voiceai.modules.auth.tests.test_tenant_context import _service, _tenant_user, _TenantFakeStore

PARTNER_A = "30d66f1f-0f13-44e2-aa3d-31f4541e6d43"
PARTNER_B = "731a9706-f4c5-4009-ae61-c7d58ef53926"
TENANT_A = "6b2509e55d78fc32c6f7f5a1"


class _BridgeStore(_TenantFakeStore):
    """The tenant fake plus the slug lookups `tenant_for_partner` needs."""

    async def get_tenant_by_slug(self, slug: str) -> Tenant | None:
        return next((t for t in self.tenants.values() if t.slug == slug), None)

    async def save_tenant(self, tenant: Tenant) -> None:
        self.tenants[tenant.tenant_id] = tenant


def _auth_client(partner: str) -> FakeAuthClient:
    return FakeAuthClient(
        validate_result={"user_id": "u-1", "partner_id": partner, "is_active": True},
        roles_result={"hierarchy": 0},
    )


def _bridged_resolver(store: _BridgeStore, partner: str, cache: FakeCache | None = None) -> ConsolePrincipalResolver:
    return ConsolePrincipalResolver(_auth_client(partner), cache, None, _service(store), tenant_bridge=True)


@pytest.mark.asyncio
class TestResolverMapsPartnerToTenant:
    async def test_bridge_off_keeps_the_raw_partner_id(self):
        resolver = ConsolePrincipalResolver(_auth_client(PARTNER_A), None, None, _service(_BridgeStore()))
        context, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "r")
        assert principal.tenant_id == PARTNER_A
        assert context.tenant_id == PARTNER_A

    async def test_bridge_on_uses_the_existing_tenant_for_the_partner(self):
        store = _BridgeStore()
        store.tenants[TENANT_A] = Tenant(tenant_id=TENANT_A, slug=PARTNER_A, name="Owner")
        context, principal = await _bridged_resolver(store, PARTNER_A).resolve_request_identity(
            None, "Bearer a.b.c", "r"
        )
        assert principal.tenant_id == TENANT_A
        assert principal.partner_id == PARTNER_A  # the console UUID stays available for console-core calls
        assert context.tenant_id == TENANT_A

    async def test_new_partner_gets_a_tenant_on_first_use_and_the_same_one_after(self):
        store = _BridgeStore()
        _, first = await _bridged_resolver(store, PARTNER_B).resolve_request_identity(None, "Bearer a.b.c", "r")
        _, second = await _bridged_resolver(store, PARTNER_B).resolve_request_identity(None, "Bearer a.b.c", "r")
        assert first.tenant_id == second.tenant_id
        assert first.tenant_id != PARTNER_B
        assert len(store.tenants) == 1
        assert next(iter(store.tenants.values())).slug == PARTNER_B

    async def test_two_partners_never_share_a_tenant(self):
        store = _BridgeStore()
        _, a = await _bridged_resolver(store, PARTNER_A).resolve_request_identity(None, "Bearer a.b.c", "r")
        _, b = await _bridged_resolver(store, PARTNER_B).resolve_request_identity(None, "Bearer a.b.c", "r")
        assert a.tenant_id != b.tenant_id
        assert len(store.tenants) == 2

    async def test_cached_principal_keeps_the_mapped_tenant_and_partner(self):
        store, cache = _BridgeStore(), FakeCache()
        store.tenants[TENANT_A] = Tenant(tenant_id=TENANT_A, slug=PARTNER_A, name="Owner")
        resolver = _bridged_resolver(store, PARTNER_A, cache)
        await resolver.resolve_request_identity(None, "Bearer a.b.c", "r")
        # A second resolver sharing only the cache must answer from it with the same identity.
        cold = ConsolePrincipalResolver(FakeAuthClient(validate_result=None), cache, None, None, tenant_bridge=True)
        _, principal = await cold.resolve_request_identity(None, "Bearer a.b.c", "r")
        assert (principal.tenant_id, principal.partner_id) == (TENANT_A, PARTNER_A)


def _bridged_principal(tenant: str = TENANT_A, partner: str = PARTNER_A) -> Principal:
    return Principal(
        user_id="usr-tenant", email=None, org_id="acme", tenant_id=tenant, role="owner", partner_id=partner
    )


@pytest.mark.asyncio
class TestMeWithBridgedPrincipal:
    async def test_existing_local_user_passes_once_the_tenant_is_translated(self):
        store = _BridgeStore()
        store.users["usr-tenant"] = _tenant_user(tenant_id=TENANT_A)
        user, _ = await _service(store).me(_bridged_principal())
        assert user.user_id == "usr-tenant"

    async def test_another_partners_tenant_still_reads_as_missing(self):
        store = _BridgeStore()
        store.users["usr-tenant"] = _tenant_user(tenant_id=TENANT_A)
        with pytest.raises(AuthNotFoundError, match="User not found"):
            await _service(store).me(_bridged_principal(tenant="6b2509e55d78fc32c6f7f5a2", partner=PARTNER_B))


class _Grpc:
    def __init__(self, result=None, error: Exception | None = None):
        self._result, self._error = result, error

    async def get_user_details(self, user_id):
        if self._error:
            raise self._error
        return self._result


@pytest.mark.asyncio
class TestMeForConsoleOnlyUsers:
    @staticmethod
    def _patch(monkeypatch, client):
        monkeypatch.setattr("voiceai.modules.auth.adapters.console_grpc.get_talko_auth_service_client", lambda: client)

    async def test_console_only_user_gets_the_mapped_tenant(self, monkeypatch):
        self._patch(monkeypatch, _Grpc({"user_id": "usr-tenant", "email": "n@x.test", "partner_id": PARTNER_A}))
        user, _ = await _service(_BridgeStore()).me(_bridged_principal())
        assert user.tenant_id == TENANT_A
        assert user.partner_id == PARTNER_A

    async def test_partner_mismatch_is_rejected(self, monkeypatch):
        self._patch(monkeypatch, _Grpc({"user_id": "usr-tenant", "email": "n@x.test", "partner_id": PARTNER_B}))
        with pytest.raises(InvalidCredentialsError):
            await _service(_BridgeStore()).me(_bridged_principal())

    async def test_unknown_user_is_unauthorized(self, monkeypatch):
        self._patch(monkeypatch, _Grpc({}))
        with pytest.raises(InvalidCredentialsError):
            await _service(_BridgeStore()).me(_bridged_principal())

    async def test_console_core_outage_is_503_not_a_sign_out(self, monkeypatch):
        self._patch(monkeypatch, _Grpc(error=ConnectionError("down")))
        with pytest.raises(DependencyUnavailableError):
            await _service(_BridgeStore()).me(_bridged_principal())
