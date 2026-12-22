"""Wire schemas (request bodies and views)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from voiceai.modules.campaigns import constants as C

__all__ = [
    "CampaignCreate",
    "AttemptView",
    "CampaignView",
    "ChunkResult",
    "DncBody",
    "RecipientView",
    "UploadComplete",
    "UploadView",
]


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
    pacing_ratio: int = Field(default=C.DEFAULT_PACING_RATIO, ge=1, le=C.MAX_PACING_RATIO)
    max_call_seconds: int | None = Field(default=None, ge=C.MIN_CALL_SECONDS, le=C.MAX_CALL_SECONDS_LIMIT)
    daily_call_cap: int | None = Field(default=None, ge=1, le=C.MAX_DAILY_CALL_CAP)
    cap_timezone: str = C.DEFAULT_CAP_TIMEZONE
    scheduled_at: datetime | None = None
    purpose: Literal["promotional", "transactional", "service"] = "service"
    window_start: str | None = Field(default=None, pattern=C.HHMM_PATTERN)
    window_end: str | None = Field(default=None, pattern=C.HHMM_PATTERN)

    @field_validator("cap_timezone")
    @classmethod
    def _cap_timezone_is_real(cls, value: str) -> str:
        """A zone name the server knows; a typo must fail loudly, not silently reset at the wrong midnight."""
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError("unknown time zone") from exc
        return value

    @field_validator("scheduled_at")
    @classmethod
    def _schedule_has_a_zone(cls, value: datetime | None) -> datetime | None:
        """A start time without a zone is ambiguous (the server is not in the caller's zone): refuse it."""
        if value is not None and value.tzinfo is None:
            raise ValueError("scheduled_at must include a time zone offset")
        return value

    @model_validator(mode="after")
    def _window_is_a_forward_pair(self) -> CampaignCreate:
        """Both or neither; start strictly before end (narrowing only, never midnight-crossing)."""
        if (self.window_start is None) != (self.window_end is None):
            raise ValueError("window_start and window_end go together")
        if self.window_start and self.window_end and self.window_start >= self.window_end:
            raise ValueError("window_start must be before window_end")
        return self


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
    pacing_ratio: int = C.DEFAULT_PACING_RATIO
    max_call_seconds: int | None = None
    daily_call_cap: int | None = None
    cap_timezone: str = C.DEFAULT_CAP_TIMEZONE
    #: Calls placed so far today; filled only for a campaign with a daily limit.
    daily_calls_today: int | None = None
    scheduled_at: datetime | None = None
    purpose: str
    window_start: str | None
    window_end: str | None
    created_at: datetime
    archived: bool = False
    counts: dict[str, int] = Field(default_factory=dict)
    eta: dict[str, float] | None = None


class RecipientView(BaseModel):
    """One recipient row (phone is the customer's own data, returned only to their tenant)."""

    model_config = ConfigDict(from_attributes=True)

    recipient_id: str
    phone_e164: str
    status: C.RecipientStatus
    attempt_count: int
    timezone: str | None = None
    timezone_source: str = "unknown"
    skip_reason: str | None = None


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


class LeadListImport(BaseModel):
    """Which saved lead lists to copy into a campaign, with an optional explicit consent attestation."""

    model_config = ConfigDict(extra="forbid")

    lead_list_ids: list[str] = Field(min_length=1, max_length=C.MAX_IMPORT_LISTS)
    consent_source: str | None = Field(default=None, min_length=1, max_length=128)
    consent_at: datetime | None = None

    @model_validator(mode="after")
    def _consent_is_a_pair(self) -> "LeadListImport":
        if (self.consent_source is None) != (self.consent_at is None):
            raise ValueError("consent_source and consent_at must be given together")
        return self


class LeadListImportResult(BaseModel):
    """Counts and the capped list of bad leads."""

    accepted: int
    duplicates: int
    invalid: int
    errors: list[tuple[int, str]] = Field(default_factory=list)


class DncBody(BaseModel):
    """A batch of phone numbers (any common format; normalized to E.164)."""

    model_config = ConfigDict(extra="forbid")

    phones: list[str] = Field(min_length=1, max_length=C.MAX_DNC_BATCH)


class AttemptView(BaseModel):
    """One attempt as shown on a recipient's timeline."""

    model_config = ConfigDict(from_attributes=True)

    attempt_id: str
    state: C.AttemptState
    disposition: str | None = None
    started_at: datetime | None = None
    outcome_at: datetime | None = None
    talk_seconds: int = 0
    total_seconds: int = 0
    billing_state: C.BillingState = C.BillingState.NOT_APPLICABLE
    reason: str | None = None
    hangup_cause: str | None = None
    recording_url: str | None = None
