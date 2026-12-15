"""Lead_lists wire shapes: views only (Feature 1).

The one write path (`POST /lead-lists/csv`) is multipart — file + a
`field_mapping` JSON string form field — so it has no pydantic body schema;
the controller parses `field_mapping` itself and the service validates it.
The service returns models, never raw dicts — controllers serialize these.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["CampaignLeadView", "LeadListView"]


class LeadListView(BaseModel):
    """One lead list on the wire."""

    model_config = ConfigDict(from_attributes=True)

    list_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    source_type: str = Field(..., min_length=1)
    field_mapping: dict[str, str] = Field(default_factory=dict)
    duplicate_option: str = Field(..., min_length=1)
    lead_count: int
    sync_mode: str = Field(..., min_length=1)
    last_synced_at: str | None = None
    created_at: datetime


class CampaignLeadView(BaseModel):
    """One lead row on the wire."""

    model_config = ConfigDict(from_attributes=True)

    lead_id: str = Field(..., min_length=1)
    lead_list_id: str = Field(..., min_length=1)
    phone: str = Field(..., min_length=1)
    name: str | None = None
    custom_fields: dict[str, object] = Field(default_factory=dict)  # why: CSV columns are free-form
