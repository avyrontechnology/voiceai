"""Persisted widget secrets: one per agent with the embed enabled (spec 0038 Phase E).

Tenant-stamped row in the `agent_widget_secrets` collection; `id` is pinned
to `agent_id` (one row per agent, upsert-by-natural-key — the `AgentPrompts`
precedent). The plaintext secret is never stored, only its SHA-256 digest
(the `ApiKey`/`auth/static_methods.py::token_hash` pattern) — but this is
deliberately NOT an `ApiKey`: that model resolves to a full `Principal`
(org/tenant/teams/roles), far too broad to paste into public HTML. A widget
secret resolves to nothing but `(agent_id, tenant_id)`.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from voiceai.database.base import BaseFields

__all__ = ["AgentWidgetSecret"]


class AgentWidgetSecret(BaseFields):
    """One agent's embed credential.

    Attributes:
        agent_id: The agent this secret authenticates chat turns for
            (also the row's pinned `id` — one secret per agent).
        secret_hash: SHA-256 digest of the current plaintext secret.
        previous_secret_hash: The prior digest, kept for a rotation grace
            window so an already-deployed embed snippet does not break the
            instant it is rotated — `None` outside that window.
        rotated_at: When the secret was last rotated, or `None` if never.
    """

    agent_id: str = Field(..., min_length=1)
    secret_hash: str = Field(..., min_length=1)
    previous_secret_hash: str | None = None
    rotated_at: datetime | None = None
