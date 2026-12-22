"""Lead_lists mapping helpers: models into wire shapes (AGENTS.md rule 1g).

Small formatting/mapping functions; the service orchestrates, these translate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from voiceai.common.pagination import Page
from voiceai.modules.lead_lists.models import CampaignLead, LeadList
from voiceai.modules.lead_lists.schemas import CampaignLeadView, LeadListView


__all__ = ["wire_lead", "wire_lead_list", "wire_lead_list_list", "wire_lead_page"]


def wire_lead_list(lead_list: LeadList) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one lead list for a response."""
    return LeadListView.model_validate(lead_list).model_dump(mode="json")


def wire_lead(lead: CampaignLead) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one lead for a response."""
    return CampaignLeadView.model_validate(lead).model_dump(mode="json")


def wire_lead_list_list(lead_lists: Sequence[LeadList]) -> list[dict[str, Any]]:  # why: wire payloads are JSON-shaped
    """Shape every lead list for the listing endpoint, in input order."""
    return [wire_lead_list(lead_list) for lead_list in lead_lists]


def wire_lead_page(page: Page[CampaignLead]) -> Page[CampaignLeadView]:
    """Map a page of `CampaignLead` into its wire view, counters unchanged."""
    return Page[CampaignLeadView](
        items=[CampaignLeadView.model_validate(lead) for lead in page.items],
        total=page.total,
        page=page.page,
        page_size=page.page_size,
    )
