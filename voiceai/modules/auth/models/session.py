"""Session schema: server-side session records (spec 0005, C2; T2 greenfield).

Greenfield deltas (T2): inherits :class:`voiceai.database.base.BaseFields`; the
repository pins `id` to `token_hash`. `kind` gains ``refresh`` — opaque rotating
refresh tokens (the JWT access token itself is stateless and never stored).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from voiceai.database.base import BaseFields

__all__ = ["SessionKind", "SessionRecord"]

#: Session-record kinds on the shared ledger: login sessions, single-use ws
#: tickets, and opaque JWT refresh tokens.
SessionKind = Literal["session", "ws-ticket", "refresh"]


class SessionRecord(BaseFields):
    """Server-side session record keyed by token hash.

    `tenant_id` (inherited from `BaseFields`) is stamped explicitly by the
    writer (spec 0040); the `_sync_tenant_from_org` model validator is
    retired. `org_id` stays populated but deprecated.
    """

    token_hash: str
    user_id: str
    org_id: str = "default"
    kind: SessionKind = "session"
    expires_at: datetime
    #: JWT revocation stamp copied from the user row at mint; a refresh whose stamp
    #: trails the row was rotated out by a password change or logout-all.
    token_version: int = 0
    #: ``kind="ws-ticket"`` only (console-core migration Phase 6): the minting
    #: principal's own fields, carried on the ticket itself so redeem rebuilds
    #: it directly instead of re-fetching a local `User` row — the only way a
    #: console-core-resolved principal (no matching local row at all) can ever
    #: redeem a ticket. Unset (defaults) for every other kind.
    email: str | None = None
    role: str | None = None
    auth_type: str | None = None
    scopes: list[str] = Field(default_factory=list)
    key_id: str | None = None
