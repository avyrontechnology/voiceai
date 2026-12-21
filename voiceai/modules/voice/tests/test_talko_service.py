"""Talko service credential (spec 0092): cross-tenant DID resolve and partner-scoped call tickets."""

from __future__ import annotations

from typing import Any

import pytest
from dependency_injector import providers
from httpx import ASGITransport, AsyncClient

from voiceai.common.errors import NotFoundError
from voiceai.common.tenancy import TenantContext, bind_tenant
from voiceai.core.app_factory import create_app
from voiceai.core.container import _scoped_collection, build_container
from voiceai.core.db import InMemoryDatabase
from voiceai.core.environment import Environment
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules import voice as voice_module
from voiceai.modules.auth.models.tenant import Tenant
from voiceai.modules.auth.tests.test_service import _JWT, FakeAuthStore, _make_service
from voiceai.modules.numbers.directory import TalkoNumberDirectory
from voiceai.modules.numbers.errors import NumberUnassignedError
from voiceai.modules.numbers.models import PhoneNumber
from voiceai.modules.numbers.repository import PhoneNumberRepository

SECRET = "svc-secret-for-tests"
PARTNER_A = "30d66f1f-0f13-44e2-aa3d-31f4541e6d43"
PARTNER_B = "11111111-2222-3333-4444-555555555555"
DID = "917948568679"


async def _directory(*rows: tuple[str, PhoneNumber]) -> TalkoNumberDirectory:
    """A directory over rows written by different tenants, read through the unscoped driver."""
    db = InMemoryDatabase()
    for tenant, number in rows:
        with bind_tenant(TenantContext(tenant_id=tenant, request_id="seed")):
            await PhoneNumberRepository(_scoped_collection(db, Collections.PLATFORM_NUMBERS, PhoneNumber)).create(
                number
            )
    return TalkoNumberDirectory(
        PhoneNumberRepository(InMemoryRepository(db, Collections.PLATFORM_NUMBERS, PhoneNumber))
    )


def _number(number: str = DID, agent: str | None = "agent-1", partner: str | None = PARTNER_A) -> PhoneNumber:
    return PhoneNumber(number=number, assigned_agent_id=agent, talko_partner_id=partner, talko_vendor_config_id="vc-1")


# --- the cross-tenant directory -------------------------------------------------------------


async def test_resolve_finds_a_number_owned_by_any_tenant_pinned_to_its_partner() -> None:
    directory = await _directory(("tenant-a", _number()), ("tenant-b", _number("919900000000", "agent-b", PARTNER_B)))
    assert await directory.resolve("+91 79485 68679", PARTNER_A) == {
        "agent_id": "agent-1",
        "talko_partner_id": PARTNER_A,
        "talko_vendor_config_id": "vc-1",
    }
    assert (await directory.resolve("919900000000", PARTNER_B))["agent_id"] == "agent-b"


async def test_a_numbers_other_partner_unassigned_unknown_look_identical() -> None:
    directory = await _directory(("tenant-a", _number()), ("tenant-a", _number("919811111111", agent=None)))
    for number, partner in [(DID, PARTNER_B), ("919811111111", PARTNER_A), ("910000000000", PARTNER_A)]:
        with pytest.raises(NumberUnassignedError):
            await directory.resolve(number, partner)


async def test_without_a_partner_only_an_unambiguous_match_resolves() -> None:
    one = await _directory(("tenant-a", _number()))
    assert (await one.resolve(DID, None))["talko_partner_id"] == PARTNER_A
    clash = await _directory(("tenant-a", _number()), ("tenant-b", _number(partner=PARTNER_B)))
    with pytest.raises(NumberUnassignedError):
        await clash.resolve(DID, None)


# --- the partner ticket ---------------------------------------------------------------------


async def test_partner_ticket_acts_as_that_tenant_with_calls_scope_only_and_is_single_use() -> None:
    store = FakeAuthStore()
    await store.save_tenant(Tenant(tenant_id="tenant-a", slug=PARTNER_A, name="A"))
    service = _make_service(store, _JWT)
    ticket, expires_in = await service.mint_partner_ticket(PARTNER_A.upper())
    assert expires_in > 0
    principal = await service.redeem_ticket(ticket)
    assert principal is not None
    assert (principal.tenant_id, principal.role, principal.auth_type) == ("tenant-a", "member", "service")
    assert principal.scopes == ["calls:write"]
    assert await service.redeem_ticket(ticket) is None, "a ticket is single use"


async def test_partner_ticket_for_an_unknown_partner_is_a_404_and_creates_nothing() -> None:
    store = FakeAuthStore()
    service = _make_service(store, _JWT)
    with pytest.raises(NotFoundError):
        await service.mint_partner_ticket(PARTNER_B)
    with pytest.raises(NotFoundError):
        await service.mint_partner_ticket("   ")
    assert store.tenants == {} and store.sessions == {}


# --- the routes -----------------------------------------------------------------------------


class _FakeDirectory:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []

    async def resolve(self, number: str, partner_id: str | None) -> dict[str, Any]:
        self.asked.append((number, partner_id))
        if partner_id != PARTNER_A:
            raise NumberUnassignedError(number)
        return {"agent_id": "agent-1", "talko_partner_id": PARTNER_A}


async def _client(secret: str = SECRET) -> tuple[AsyncClient, _FakeDirectory]:
    env = Environment(talko_service_secret=secret)
    container = build_container(env)
    fake = _FakeDirectory()
    store = FakeAuthStore()
    await store.save_tenant(Tenant(tenant_id="tenant-a", slug=PARTNER_A, name="A"))
    container.numbers_directory.override(providers.Object(fake))
    container.auth_service.override(providers.Object(_make_service(store, _JWT)))
    app = create_app(env=env, container=container, modules=[voice_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://svc.test"), fake


R = "/api/v1/talko/service/resolve"
T = "/api/v1/talko/service/ws-ticket"
AUTH = {"X-Talko-Service-Secret": SECRET}


async def test_routes_are_absent_until_a_secret_is_configured() -> None:
    c, _ = await _client(secret="")
    assert (await c.get(R, params={"number": DID}, headers=AUTH)).status_code == 404
    assert (await c.post(T, json={"partner_id": PARTNER_A}, headers=AUTH)).status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-Talko-Service-Secret": "nope"}, {"Authorization": f"Bearer {SECRET}"}])
async def test_wrong_or_missing_credential_is_a_401(headers: dict[str, str]) -> None:
    c, fake = await _client()
    assert (await c.get(R, params={"number": DID}, headers=headers)).status_code == 401
    assert (await c.post(T, json={"partner_id": PARTNER_A}, headers=headers)).status_code == 401
    assert fake.asked == []


async def test_resolve_and_ticket_succeed_with_the_secret() -> None:
    c, fake = await _client()
    ok = await c.get(R, params={"number": DID, "partner_id": PARTNER_A}, headers=AUTH)
    assert ok.status_code == 200 and ok.json()["data"]["agent_id"] == "agent-1"
    assert fake.asked == [(DID, PARTNER_A)]
    assert (await c.get(R, params={"number": DID, "partner_id": PARTNER_B}, headers=AUTH)).status_code == 404
    ticket = await c.post(T, json={"partner_id": PARTNER_A}, headers=AUTH)
    data = ticket.json()["data"]
    assert ticket.status_code == 200 and data["ticket"] and data["expires_in"] == 60
    assert (await c.post(T, json={"partner_id": PARTNER_B}, headers=AUTH)).status_code == 404
