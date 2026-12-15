"""Widget pure helpers: shaping a stored row into the public-auth tuple.

Impure secret minting lives in `utils.py`.
"""

from __future__ import annotations

from voiceai.modules.widget.models import AgentWidgetSecret

__all__ = ["row_as_principal"]


def row_as_principal(row: AgentWidgetSecret) -> tuple[str, str] | None:
    """Narrow a resolved row to the public-auth tuple, or `None` for an untenanted row.

    Args:
        row: A row already matched by digest (current or previous).

    Returns:
        `(agent_id, tenant_id)`, or `None` if the row somehow has no tenant.
    """
    if row.tenant_id is None:
        return None
    return row.agent_id, row.tenant_id
