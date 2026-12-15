"""Guard helpers: raise the module's errors with one call (AGENTS.md rule 1c)."""

from __future__ import annotations

from voiceai.modules.lead_lists import constants as C
from voiceai.modules.lead_lists.errors import LeadListNotFoundError
from voiceai.modules.lead_lists.models import LeadList

__all__ = ["ensure_lead_list_found"]


def ensure_lead_list_found(lead_list: LeadList | None, lead_list_id: str) -> LeadList:
    """Return the lead list, or raise the no-oracle 404.

    Args:
        lead_list: The stored row, or `None` when the tenant-scoped read
            found nothing (unknown, foreign, or soft-deleted).
        lead_list_id: The addressed list (echoed — ids are not secrets).

    Returns:
        The lead list, narrowed to non-`None`.

    Raises:
        LeadListNotFoundError: When no row resolved.
    """
    if lead_list is None:
        raise LeadListNotFoundError(
            C.LEAD_LIST_UNKNOWN_MESSAGE,
            details={"lead_list_id": lead_list_id},
        )
    return lead_list
