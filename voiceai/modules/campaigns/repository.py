"""Storage facade: the five stores the service needs, bundled so wiring swaps adapters in one place."""

from __future__ import annotations

from dataclasses import dataclass

from voiceai.modules.campaigns.ports import (
    AttemptStore,
    CampaignStore,
    DailyCounter,
    DncStore,
    RecipientStore,
    UploadStore,
)

__all__ = ["CampaignsRepository"]


@dataclass(frozen=True)
class CampaignsRepository:
    """Campaign, recipient, attempt and upload stores (memory now, Mongo/Redis via adapters)."""

    campaigns: CampaignStore
    recipients: RecipientStore
    attempts: AttemptStore
    uploads: UploadStore
    dnc: DncStore
    daily: DailyCounter | None = None
