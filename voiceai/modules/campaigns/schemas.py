"""Wire schemas (request bodies and views)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from voiceai.modules.campaigns import constants as C

__all__ = ["CampaignCreate", "CampaignView", "ChunkResult", "RecipientView", "UploadComplete", "UploadView"]


class CampaignCreate(BaseModel):
    """Create a draft campaign."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=C.MAX_NAME_LENGTH)
    agent_id: str = Field(min_length=1)
    from_numbers: list[str] = Field(default_factory=list, max_length=100)
    max_concurrency: int = Field(default=C.DEFAULT_MAX_CONCURRENCY, ge=1, le=C.MAX_CONCURRENCY)
    shards: int = Field(default=C.DEFAULT_SHARDS, ge=1, le=C.MAX_SHARDS)
    max_attempts: int = Field(default=C.DEFAULT_MAX_ATTEMPTS, ge=1, le=C.MAX_ATTEMPTS_LIMIT)
    retry_delay_seconds: int = Field(
        default=C.DEFAULT_RETRY_DELAY_SECONDS, ge=C.MIN_RETRY_DELAY_SECONDS, le=C.DEFAULT_RETRY_MAX_DELAY_SECONDS
    )
    retry_max_delay_seconds: int = Field(
        default=C.DEFAULT_RETRY_MAX_DELAY_SECONDS, ge=C.MIN_RETRY_DELAY_SECONDS, le=C.DEFAULT_RETRY_MAX_DELAY_SECONDS
    )


class CampaignView(BaseModel):
    """Campaign as returned to clients, with live counters and ETA."""

    model_config = ConfigDict(from_attributes=True)

    campaign_id: str
    name: str
    agent_id: str
    status: C.CampaignStatus
    shards: int
    max_concurrency: int
    from_numbers: list[str]
    max_attempts: int
    retry_delay_seconds: int
    retry_max_delay_seconds: int
    created_at: datetime
    counts: dict[str, int] = Field(default_factory=dict)
    eta: dict[str, float] | None = None


class RecipientView(BaseModel):
    """One recipient row (phone is the customer's own data, returned only to their tenant)."""

    model_config = ConfigDict(from_attributes=True)

    recipient_id: str
    phone_e164: str
    status: C.RecipientStatus
    attempt_count: int


class UploadView(BaseModel):
    """Upload session after creation."""

    upload_id: str
    offset: int = 0


class ChunkResult(BaseModel):
    """State after appending a chunk (idempotent per offset)."""

    upload_id: str
    offset: int
    accepted: int
    duplicates: int
    invalid: int


class UploadComplete(ChunkResult):
    """Final counts and the capped list of bad rows."""

    errors: list[tuple[int, str]] = Field(default_factory=list)
