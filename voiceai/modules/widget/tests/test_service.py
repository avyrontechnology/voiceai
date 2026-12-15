"""WidgetService units over the real repository on an in-memory database.

No container, no network (lead_lists/chat `test_service.py` precedent): the
repository is the real `WidgetSecretsRepository` — a `TenantScopedRepository`
admin view plus the raw unscoped view — over `InMemoryRepository`, so the
natural-key pin, the rotation grace window, and fail-closed revocation all
run for real.
"""

from __future__ import annotations

from typing import Any

import pytest

from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.database.scoped import TenantScopedRepository
from voiceai.modules.widget.errors import WidgetConflictError, WidgetNotFoundError
from voiceai.modules.widget.models import AgentWidgetSecret
from voiceai.modules.widget.repository import WidgetSecretsRepository
from voiceai.modules.widget.service import WidgetService

AGENT_ID = "agt-1"
OTHER_AGENT_ID = "agt-2"
UNKNOWN_AGENT_ID = "agt-unknown"
TENANT_ID = "acme"


def _chat_config() -> dict[str, Any]:
    """An agent config dict the definitions double serves."""
    return {"agent_name": "Chat", "channels": ["chat"], "tasks": []}


class FakeDefinitions:
    """In-memory definitions double; missing ids read as missing (scoped-port semantics)."""

    def __init__(self, records: dict[str, dict[str, Any]] | None = None) -> None:
        self.records: dict[str, dict[str, Any]] = dict(records or {})

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        """Answer the stored config, or `None` for unknown-or-foreign ids."""
        return self.records.get(agent_id)


def _service_over(db: InMemoryDatabase, *, tenant_id: str, records: dict[str, dict[str, Any]]) -> WidgetService:
    """Build a `WidgetService` bound to `tenant_id`, sharing `db`'s backing store."""
    unscoped = InMemoryRepository(db, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret)
    scoped = TenantScopedRepository(
        InMemoryRepository(db, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret),
        tenant_id,
        Collections.AGENT_WIDGET_SECRETS,
    )
    return WidgetService(WidgetSecretsRepository(scoped, unscoped), definitions=FakeDefinitions(records))


def _service(records: dict[str, dict[str, Any]] | None = None) -> WidgetService:
    """A single-tenant service with both agent ids known by default."""
    known = records if records is not None else {AGENT_ID: _chat_config(), OTHER_AGENT_ID: _chat_config()}
    return _service_over(InMemoryDatabase(), tenant_id=TENANT_ID, records=known)


async def test_issue_secret_mints_a_plaintext_once_and_stores_only_its_digest() -> None:
    service = _service()
    row, plaintext = await service.issue_secret(AGENT_ID)
    assert row.agent_id == AGENT_ID
    assert row.secret_hash != plaintext
    assert await service.authenticate(plaintext) == (AGENT_ID, TENANT_ID)


async def test_issue_secret_twice_conflicts() -> None:
    service = _service()
    await service.issue_secret(AGENT_ID)
    with pytest.raises(WidgetConflictError):
        await service.issue_secret(AGENT_ID)


async def test_issue_secret_for_unknown_agent_is_not_found() -> None:
    service = _service({})
    with pytest.raises(WidgetNotFoundError):
        await service.issue_secret(UNKNOWN_AGENT_ID)


async def test_rotate_without_an_existing_secret_is_not_found() -> None:
    service = _service()
    with pytest.raises(WidgetNotFoundError):
        await service.rotate_secret(AGENT_ID)


async def test_rotate_keeps_the_old_secret_working_for_one_grace_window() -> None:
    service = _service()
    _row, old_plaintext = await service.issue_secret(AGENT_ID)
    _row, new_plaintext = await service.rotate_secret(AGENT_ID)

    assert await service.authenticate(new_plaintext) == (AGENT_ID, TENANT_ID)
    assert await service.authenticate(old_plaintext) == (AGENT_ID, TENANT_ID)


async def test_rotate_twice_drops_the_oldest_secret() -> None:
    service = _service()
    _row, first = await service.issue_secret(AGENT_ID)
    await service.rotate_secret(AGENT_ID)
    await service.rotate_secret(AGENT_ID)

    assert await service.authenticate(first) is None


async def test_revoke_fails_both_the_current_and_previous_secret_closed() -> None:
    service = _service()
    _row, current = await service.issue_secret(AGENT_ID)
    _row, rotated = await service.rotate_secret(AGENT_ID)
    await service.revoke_secret(AGENT_ID)

    assert await service.authenticate(current) is None
    assert await service.authenticate(rotated) is None


async def test_revoke_without_an_existing_secret_is_not_found() -> None:
    service = _service()
    with pytest.raises(WidgetNotFoundError):
        await service.revoke_secret(AGENT_ID)


async def test_authenticate_rejects_none_and_garbage_secrets() -> None:
    service = _service()
    assert await service.authenticate(None) is None
    assert await service.authenticate("not-a-real-secret") is None


async def test_authenticate_resolves_to_the_tenant_that_issued_the_secret() -> None:
    """The public lookup is tenant-discovering, not tenant-filtered: each secret
    carries its own minting tenant regardless of which service instance asks.
    """
    db = InMemoryDatabase()
    acme = _service_over(db, tenant_id="acme", records={AGENT_ID: _chat_config()})
    umbrella = _service_over(db, tenant_id="umbrella", records={OTHER_AGENT_ID: _chat_config()})
    _row, acme_secret = await acme.issue_secret(AGENT_ID)
    _row, umbrella_secret = await umbrella.issue_secret(OTHER_AGENT_ID)

    assert await acme.authenticate(acme_secret) == (AGENT_ID, "acme")
    assert await umbrella.authenticate(umbrella_secret) == (OTHER_AGENT_ID, "umbrella")
    assert await acme.authenticate(umbrella_secret) == (OTHER_AGENT_ID, "umbrella")


async def test_get_status_reports_rotated_at_after_a_rotation() -> None:
    service = _service()
    await service.issue_secret(AGENT_ID)
    before = await service.get_status(AGENT_ID)
    assert before is not None
    assert before.rotated_at is None

    await service.rotate_secret(AGENT_ID)
    after = await service.get_status(AGENT_ID)
    assert after is not None
    assert after.rotated_at is not None


async def test_get_status_for_an_unknown_agent_is_none() -> None:
    service = _service()
    assert await service.get_status(UNKNOWN_AGENT_ID) is None
