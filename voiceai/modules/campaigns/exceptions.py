"""Guard helpers: raise the module's errors with one call (AGENTS.md rule 1c)."""

from __future__ import annotations

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.errors import CampaignNotFoundError
from voiceai.modules.campaigns.models import Campaign

__all__ = ["ensure_campaign_found"]


def ensure_campaign_found(campaign: Campaign | None, campaign_id: str, tenant_id: str) -> Campaign:
    """Return the campaign, or the no-oracle 404 when unknown or owned by another tenant."""
    if campaign is None or campaign.tenant_id != tenant_id:
        raise CampaignNotFoundError(C.NOT_FOUND_MESSAGE, details={"campaign_id": campaign_id})
    return campaign
