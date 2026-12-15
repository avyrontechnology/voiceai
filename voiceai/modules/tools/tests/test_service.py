"""Tools service behavior over throwaway stores (spec 0029, slice 1)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from voiceai.common.constants import MAX_PAGE_SIZE
from voiceai.common.tenancy import SYSTEM_TENANT_ID
from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.database.scoped import TenantScopedRepository
from voiceai.modules.tools.errors import InvalidToolError, ToolForbiddenError, ToolNotFoundError
from voiceai.modules.tools.models import OwnerScope, PartnerCredential, PartnerIntegration, ToolDefinition
from voiceai.modules.tools.models import IntegrationTemplate
from voiceai.modules.tools.repository import ToolsRepository, VaultRepository
from voiceai.modules.tools.service import ToolsService
from voiceai.modules.tools.static_methods import build_tool_id, is_system_row


def _vault_views(db: InMemoryDatabase, tenant_id: str) -> VaultRepository:
    """Vault views bound to one tenant (mirrors `test_integrations.py::_repos`)."""
    return VaultRepository(
        credentials=TenantScopedRepository(
            InMemoryRepository[PartnerCredential](db, Collections.PARTNER_CREDENTIALS, PartnerCredential),
            tenant_id,
            Collections.PARTNER_CREDENTIALS,
        ),
        integrations=TenantScopedRepository(
            InMemoryRepository[PartnerIntegration](db, Collections.PARTNER_INTEGRATIONS, PartnerIntegration),
            tenant_id,
            Collections.PARTNER_INTEGRATIONS,
        ),
        templates=TenantScopedRepository(
            InMemoryRepository[IntegrationTemplate](db, Collections.INTEGRATION_TEMPLATES, IntegrationTemplate),
            tenant_id,
            Collections.INTEGRATION_TEMPLATES,
        ),
    )


def _service(
    tenant_id: str = "acme",
    db: InMemoryDatabase | None = None,
    *,
    credentials: VaultRepository | None = None,
) -> ToolsService:
    """Service with system + tenant views (shared db proves isolation)."""
    database = db if db is not None else InMemoryDatabase()
    system = ToolsRepository(
        TenantScopedRepository(
            InMemoryRepository[ToolDefinition](database, Collections.TOOLS, ToolDefinition),
            SYSTEM_TENANT_ID,
            Collections.TOOLS,
        )
    )
    tenant = ToolsRepository(
        TenantScopedRepository(
            InMemoryRepository[ToolDefinition](database, Collections.TOOLS, ToolDefinition),
            tenant_id,
            Collections.TOOLS,
        )
    )
    return ToolsService(system, tenant, credentials=credentials)


def _row(kind: str = "function", name: str = "book", **overrides: object) -> ToolDefinition:
    """A tenant tool row (id re-stamped by the service)."""
    fields: dict[str, object] = {"tool_id": "pending", "kind": kind, "name": name}
    fields.update(overrides)
    return ToolDefinition(**fields)  # type: ignore[arg-type]


async def test_seed_and_list_merge_system_with_tenant() -> None:
    """Seeded internal rows list alongside tenant rows."""
    service = _service()

    assert await service.seed() == 4
    await service.create_tool(_row())

    listed = await service.list_tools()

    assert len(listed) == 5
    assert listed[0].tenant_id == SYSTEM_TENANT_ID


async def test_tenant_overrides_system_on_id_ties() -> None:
    """Same natural key: the tenant row wins the merged read."""
    service = _service()
    await service.seed()

    custom = _row(kind="webhook", name="pre_call_notify")
    await service.create_tool(custom)
    resolved = await service.get_tool("webhook:pre_call_notify")

    assert resolved.tenant_id == "acme"


async def test_cross_tenant_rows_are_invisible() -> None:
    """Another tenant's tools read as missing everywhere (no oracle)."""
    database = InMemoryDatabase()
    acme = _service("acme", database)
    globex = _service("globex", database)
    await acme.seed()
    created = await acme.create_tool(_row())

    assert [row.tool_id for row in await globex.list_tools()] == [
        row.tool_id for row in await acme.list_tools() if row.tenant_id == SYSTEM_TENANT_ID
    ]
    assert created.tool_id not in {row.tool_id for row in await globex.list_tools()}
    with pytest.raises(ToolNotFoundError):
        await globex.get_tool(created.tool_id)
    with pytest.raises(ToolNotFoundError):
        await globex.delete_tool(created.tool_id)


async def test_listing_walks_every_row_past_one_page() -> None:
    """A tenant past one page of tools lists them all, and never a foreign row (spec 0050)."""
    database = InMemoryDatabase()
    acme, globex = _service("acme", database), _service("globex", database)
    names = [f"acme_tool_{index:03d}" for index in range(MAX_PAGE_SIZE + 30)]
    for name in names:
        await acme.create_tool(_row(name=name))
    for index in range(3):
        await globex.create_tool(_row(name=f"globex_tool_{index}"))

    listed = await acme.list_tools()

    assert [row.name for row in listed] == names
    assert {row.tenant_id for row in listed} == {"acme"}


async def test_system_rows_reject_writes_with_403() -> None:
    """Internal rows are read-only to tenants (curation is code review)."""
    service = _service()
    await service.seed()

    with pytest.raises(ToolForbiddenError):
        await service.update_tool("internal:hangup", _row(kind="function", name="hangup"))
    with pytest.raises(ToolForbiddenError):
        await service.delete_tool("internal:hangup")


async def test_kinds_validate_strict() -> None:
    """Internal kind rejected on create (schema rejects unknown kinds first)."""
    service = _service()

    with pytest.raises(InvalidToolError, match="code review"):
        await service.create_tool(_row(kind="internal", name="evil"))
    with pytest.raises(ValidationError, match="banana"):
        _row(kind="banana", name="x")


def test_natural_key_and_system_predicate() -> None:
    """Key shape and system predicate are pure and pinned."""
    assert build_tool_id("webhook", "notify") == "webhook:notify"
    assert is_system_row(SYSTEM_TENANT_ID) is True
    assert is_system_row("acme") is False
    assert is_system_row(None) is False


# ── credential_id attachment (picker wiring) ──────────────────────────


def _credential(**overrides: object) -> PartnerCredential:
    """A minimal active credential row (id assigned on save)."""
    fields: dict[str, object] = {
        "provider": "github",
        "credential_type": "api_key",
        "auth_config": {},
        "encrypted_data": "envelope",
        "key_version": 1,
        "owner_org_id": "acme",
        "binding": "org_shared",
        "status": "active",
    }
    fields.update(overrides)
    return PartnerCredential(**fields)  # type: ignore[arg-type]


async def test_create_tool_with_credential_id_resolves_auth_ref() -> None:
    """A picker-supplied `credential_id` wins over any raw `auth_ref`."""
    db = InMemoryDatabase()
    vault = _vault_views(db, "acme")
    saved_cred = await vault.save_credential(_credential())
    service = _service("acme", db, credentials=vault)
    scope = OwnerScope.from_owner("acme", "acme", "u-1")

    created = await service.create_tool(
        _row(auth_ref="should-be-overridden"),
        credential_id=saved_cred.id,
        scope=scope,
    )

    assert created.auth_ref == f"cred:{saved_cred.id}"


async def test_create_tool_with_unknown_credential_id_fails_closed() -> None:
    """An unknown/foreign `credential_id` refuses the write, never a bare ref."""
    service = _service("acme", credentials=_vault_views(InMemoryDatabase(), "acme"))
    scope = OwnerScope.from_owner("acme", "acme", "u-1")

    with pytest.raises(InvalidToolError, match="unknown or not accessible"):
        await service.create_tool(_row(), credential_id="nope", scope=scope)


async def test_create_tool_with_credential_id_but_no_vault_wired_fails_closed() -> None:
    """A `credential_id` with no vault view wired refuses, rather than ignoring it."""
    service = _service("acme")  # credentials=None

    with pytest.raises(InvalidToolError, match="unavailable"):
        await service.create_tool(_row(), credential_id="cred-1", scope=OwnerScope.from_owner("acme"))


async def test_create_tool_without_credential_id_keeps_raw_auth_ref() -> None:
    """Omitting `credential_id` leaves an existing `auth_ref` untouched (back-compat)."""
    service = _service("acme", credentials=_vault_views(InMemoryDatabase(), "acme"))

    created = await service.create_tool(_row(auth_ref="cred:manual"))

    assert created.auth_ref == "cred:manual"


async def test_update_tool_with_credential_id_resolves_auth_ref() -> None:
    """Update resolves `credential_id` the same way create does."""
    db = InMemoryDatabase()
    vault = _vault_views(db, "acme")
    saved_cred = await vault.save_credential(_credential())
    service = _service("acme", db, credentials=vault)
    scope = OwnerScope.from_owner("acme", "acme", "u-1")
    created = await service.create_tool(_row())

    updated, _propagated = await service.update_tool(
        created.tool_id,
        _row(auth_ref=None),
        credential_id=saved_cred.id,
        scope=scope,
    )

    assert updated.auth_ref == f"cred:{saved_cred.id}"
