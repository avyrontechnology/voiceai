"""Lead_lists impure utilities: id minting and clock-stamped rows (AGENTS.md rule 1g).

Effectful (id/clock reads) shaping the service orchestrates; pure row
transforms live in `static_methods.py`.
"""

from __future__ import annotations

from typing import Any

from voiceai.common.datetime_utils import utc_now
from voiceai.common.ids import new_id
from voiceai.modules.lead_lists import constants as C
from voiceai.modules.lead_lists.models import CampaignLead, LeadList


def new_lead_list(name: str, field_mapping: dict[str, str], duplicate_option: str) -> LeadList:
    """Mint a fresh `LeadList` header (id assigned here, not by the repository).

    Args:
        name: Caller-chosen label.
        field_mapping: CSV column name -> target, as validated by the service.
        duplicate_option: How re-uploaded phones are handled.

    Returns:
        An unsaved `LeadList` with a fresh natural-key id.
    """
    return LeadList(
        list_id=new_id(C.LEAD_LIST_ID_PREFIX),
        name=name,
        field_mapping=dict(field_mapping),
        duplicate_option=duplicate_option,  # type: ignore[arg-type]  # why: caller-validated Literal
        last_synced_at=utc_now().isoformat(),
    )


def new_campaign_lead(lead_list_id: str, row: dict[str, Any]) -> CampaignLead:
    """Mint a fresh `CampaignLead` from one parsed CSV row.

    Args:
        lead_list_id: The owning list.
        row: One `parsed_rows_from_csv` entry (`phone`, `name`, `custom_fields`).

    Returns:
        An unsaved `CampaignLead` with a fresh natural-key id.
    """
    return CampaignLead(
        lead_id=new_id(C.CAMPAIGN_LEAD_ID_PREFIX),
        lead_list_id=lead_list_id,
        phone=row["phone"],
        name=row.get("name"),
        custom_fields=dict(row.get("custom_fields") or {}),
    )
