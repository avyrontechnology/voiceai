"""Widget runtime: admin-issued embed secrets, and the public auth check (spec 0038 Phase E).

Two distinct trust boundaries meet here (AGENTS.md rule 1b):

* Admin surface (`issue_secret`/`rotate_secret`/`revoke_secret`/`get_status`):
  an authenticated, tenant-scoped caller managing their own agent's embed —
  same shape as every other module's authenticated CRUD.
* Public surface (`authenticate`): an anonymous caller presenting a bare
  secret with no other credential. It must answer only `(agent_id,
  tenant_id)` or nothing — never a config dict, never a `Principal` — the
  one-way flow Feature 4's design calls for (`AgentWidgetSecret` is
  deliberately not an `ApiKey`).
"""

from __future__ import annotations

import logging
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.modules.auth.static_methods import token_hash
from voiceai.modules.widget import constants as C
from voiceai.modules.widget.errors import WidgetConflictError
from voiceai.modules.widget.exceptions import ensure_agent_found, ensure_secret_found
from voiceai.modules.widget.helpers import row_as_principal
from voiceai.modules.widget.models import AgentWidgetSecret
from voiceai.modules.widget.repository import WidgetSecretsRepository
from voiceai.modules.widget.utils import mint_secret, rotate_row

__all__ = ["WidgetService"]

logger: logging.Logger = get_logger(C.MODULE_NAME)


class WidgetService:
    """Issue, rotate, and verify per-agent embed secrets.

    Args:
        repository: The `agent_widget_secrets` collection (scoped + unscoped
            views — see `WidgetSecretsRepository`).
        definitions: The agents definition port (`get_agent(agent_id) ->
            dict | None`) — admin routes 404 the same no-oracle way chat does
            for an unknown/foreign agent before issuing anything.
    """

    def __init__(self, repository: WidgetSecretsRepository, definitions: Any | None = None) -> None:
        self._repository = repository
        self._definitions = definitions

    async def issue_secret(self, agent_id: str) -> tuple[AgentWidgetSecret, str]:
        """Mint a new secret for `agent_id` (isolation enforced by the scoped repository).

        Args:
            agent_id: The agent to enable embedding for.

        Returns:
            `(row, plaintext)` — the plaintext is shown exactly once; only
            its digest is ever stored.

        Raises:
            WidgetNotFoundError: Unknown/foreign agent (no-oracle 404).
            WidgetConflictError: A secret already exists — rotate it instead.
        """
        await self._resolve_agent(agent_id)
        if await self._repository.get_for_agent(agent_id) is not None:
            raise WidgetConflictError(C.SECRET_ALREADY_EXISTS_MESSAGE, details={"agent_id": agent_id})
        row, plaintext = mint_secret(agent_id)
        stored = await self._repository.save(row)
        logger.info("widget secret issued agent=%s", agent_id)
        return stored, plaintext

    async def rotate_secret(self, agent_id: str) -> tuple[AgentWidgetSecret, str]:
        """Replace `agent_id`'s secret, keeping the old digest for a grace window.

        Args:
            agent_id: The agent whose secret to rotate.

        Returns:
            `(row, plaintext)` — the new plaintext, shown exactly once.

        Raises:
            WidgetNotFoundError: No secret exists yet for this agent.
        """
        current = ensure_secret_found(await self._repository.get_for_agent(agent_id), agent_id)
        current, plaintext = rotate_row(current)
        stored = await self._repository.save(current)
        logger.info("widget secret rotated agent=%s", agent_id)
        return stored, plaintext

    async def revoke_secret(self, agent_id: str) -> None:
        """Disable `agent_id`'s embed entirely (both the current and prior digest stop working).

        Args:
            agent_id: The agent to revoke.

        Raises:
            WidgetNotFoundError: No secret exists for this agent.
        """
        ensure_secret_found(await self._repository.get_for_agent(agent_id), agent_id)
        await self._repository.revoke(agent_id)
        logger.info("widget secret revoked agent=%s", agent_id)

    async def get_status(self, agent_id: str) -> AgentWidgetSecret | None:
        """Return `agent_id`'s secret row (never the plaintext) for the admin status view."""
        return await self._repository.get_for_agent(agent_id)

    async def authenticate(self, secret: str | None) -> tuple[str, str] | None:
        """Resolve a bare secret to `(agent_id, tenant_id)`, or `None`.

        Checked against the current digest first, then the previous one (the
        rotation grace window — logged, since a deployed snippet is still
        running the old secret and should be rotated out of use soon).

        Args:
            secret: The plaintext secret from the public request, or `None`.

        Returns:
            `(agent_id, tenant_id)` on a live match, else `None` — opaque
            either way, so a public caller gets no signal to probe with.
        """
        if not secret:
            return None
        digest = token_hash(secret)
        row = await self._repository.find_by_secret_hash(digest)
        if row is not None:
            return row_as_principal(row)
        row = await self._repository.find_by_previous_secret_hash(digest)
        if row is not None:
            logger.warning("widget auth on rotated-out secret agent=%s", row.agent_id)
            return row_as_principal(row)
        return None

    async def _resolve_agent(self, agent_id: str) -> dict[str, Any]:  # why: the engine seam is raw config dicts
        """Resolve the agent config through the scoped definitions port (admin routes only)."""
        if self._definitions is None:
            logger.warning("widget agent check skipped: definitions unwired")
            stored = None
        else:
            stored = await self._definitions.get_agent(agent_id)
        return ensure_agent_found(stored, agent_id)
