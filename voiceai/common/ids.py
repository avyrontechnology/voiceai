"""Opaque identifier minting shared across modules (AGENTS.md rule 2)."""

from __future__ import annotations

import secrets
from uuid import uuid4

__all__ = ["new_id", "new_secure_id"]


def new_id(prefix: str) -> str:
    """Mint a prefixed opaque id (`usr_...`, `inv_...`, `evt_...`).

    Args:
        prefix: Short collection tag prepended to 12 hex chars.

    Returns:
        An identifier unique enough for single-process stores and readable in logs.
    """
    return f"{prefix}_{uuid4().hex[:12]}"


def new_secure_id(prefix: str) -> str:
    """Mint a prefixed id strong enough to serve as a bearer-style resume credential.

    `new_id`'s 12 hex chars (48 bits) are fine for ids only ever read back by
    an already-authenticated caller — the id is a lookup key, not the proof of
    access. Some ids (e.g. the public widget's `ChatSession.session_id`,
    which an anonymous caller presents with no other credential to resume a
    conversation) are themselves the only thing standing between one visitor
    and another visitor's session. For those, 48 bits is a weak guess space;
    use this instead.

    Args:
        prefix: Short collection tag prepended to 32 hex chars.

    Returns:
        A CSPRNG-sourced id with 128 bits of entropy.
    """
    return f"{prefix}_{secrets.token_hex(16)}"
