"""Widget secrets store: tenant-scoped admin CRUD plus an unscoped hash lookup.

Repositories touch drivers only (AGENTS.md rule 1d). Two views over the same
underlying collection, mirroring `auth/service.py::_principal_from_api_key`'s
pattern: issuing/rotating/revoking a secret is an authenticated, tenant-owned
write, but the public chat route authenticates *before* any tenant is known —
it must find the row by hash digest across every tenant, which only the raw
driver repository (no `TenantScopedRepository` filter) can do.
"""

from __future__ import annotations

from typing import Any

from voiceai.database.repository import BaseRepository
from voiceai.modules.widget.models import AgentWidgetSecret

__all__ = ["WidgetSecretsRepository"]


class WidgetSecretsRepository:
    """`agent_widget_secrets` access: scoped for admins, unscoped for the public lookup.

    Args:
        scoped: The caller's tenant view — admin issue/rotate/revoke/status.
        unscoped: The raw driver repository, with no tenant filter — the
            public route's hash lookup, which runs before any tenant binds.
    """

    def __init__(self, scoped: BaseRepository[AgentWidgetSecret], unscoped: BaseRepository[AgentWidgetSecret]) -> None:
        self._scoped = scoped
        self._unscoped = unscoped

    async def get_for_agent(self, agent_id: str) -> AgentWidgetSecret | None:
        """Return this tenant's secret row for `agent_id`, or `None`."""
        return await self._scoped.get(agent_id)

    async def save(self, secret: AgentWidgetSecret) -> AgentWidgetSecret:
        """Persist `secret` (pinned `id == agent_id`): insert, or replace in place."""
        return await self._scoped.insert(secret)

    async def revoke(self, agent_id: str) -> bool:
        """Soft-delete this tenant's secret row for `agent_id`; `True` when one was active."""
        return await self._scoped.soft_delete(agent_id)

    async def find_by_secret_hash(self, digest: str) -> AgentWidgetSecret | None:
        """Resolve a row by its current digest, across every tenant (public lookup)."""
        return await self._unscoped.find_one("secret_hash", digest)

    async def find_by_previous_secret_hash(self, digest: str) -> AgentWidgetSecret | None:
        """Resolve a row by its *previous* digest — the rotation grace window."""
        return await self._unscoped.find_one("previous_secret_hash", digest)
