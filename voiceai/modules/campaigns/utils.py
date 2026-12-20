"""Impure helpers: id minting and clock-stamped rows."""

from __future__ import annotations

from voiceai.modules.campaigns.core.scheduler import shard_for
from voiceai.modules.campaigns.models import Campaign, Recipient
from voiceai.modules.campaigns.ports import IdGenerator
from voiceai.modules.campaigns.schemas import CampaignCreate


def new_campaign(
    body: CampaignCreate, tenant_id: str, user_id: str | None, ids: IdGenerator, partner_id: str
) -> Campaign:
    """Build a draft campaign row."""
    campaign_id = ids.new_id()
    return Campaign(
        id=campaign_id,
        campaign_id=campaign_id,
        tenant_id=tenant_id,
        created_by=user_id,
        partner_id=partner_id,
        **body.model_dump(),
    )


def new_recipient(campaign: Campaign, phone: str, variables: dict[str, str], ids: IdGenerator) -> Recipient:
    """Build a pending recipient row on its stable shard."""
    recipient_id = ids.new_id()
    return Recipient(
        id=recipient_id,
        recipient_id=recipient_id,
        campaign_id=campaign.campaign_id,
        tenant_id=campaign.tenant_id,
        phone_e164=phone,
        variables=variables,
        shard=shard_for(recipient_id, campaign.shards),
    )
