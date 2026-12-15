"""Widget impure utilities: secret minting (random token + clock-stamped row).

Effectful (random bytes + clock reads) shaping the service orchestrates; the
pure row-to-tuple transform lives in `helpers.py`.
"""

from __future__ import annotations

from voiceai.common.datetime_utils import utc_now
from voiceai.modules.auth.static_methods import new_token, token_hash
from voiceai.modules.widget.models import AgentWidgetSecret

__all__ = ["mint_secret", "rotate_row"]


def mint_secret(agent_id: str) -> tuple[AgentWidgetSecret, str]:
    """Build a fresh, unsaved `AgentWidgetSecret` plus its one-time plaintext.

    No `tenant_id` here: the scoped repository's `insert` stamps it from the
    ambient tenant at save time, overwriting whatever this constructs with —
    the same pattern `lead_lists` uses, so the service never threads a
    tenant id through its own signatures.

    Args:
        agent_id: The agent being enabled (also the row's natural-key id).

    Returns:
        `(row, plaintext)` — the plaintext is never stored, only its digest.
    """
    plaintext = new_token()
    row = AgentWidgetSecret(id=agent_id, agent_id=agent_id, secret_hash=token_hash(plaintext))
    return row, plaintext


def rotate_row(current: AgentWidgetSecret) -> tuple[AgentWidgetSecret, str]:
    """Mutate `current` in place into a freshly rotated secret.

    Args:
        current: The existing row, about to be re-saved by the caller.

    Returns:
        `(current, plaintext)` — the new plaintext, shown exactly once.
    """
    plaintext = new_token()
    current.previous_secret_hash = current.secret_hash
    current.secret_hash = token_hash(plaintext)
    current.rotated_at = utc_now()
    current.touch()
    return current, plaintext
