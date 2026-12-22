"""Persisted campaign documents (all inherit BaseFields; soft delete)."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from voiceai.database.base import BaseFields
from voiceai.modules.campaigns import constants as C


class Campaign(BaseFields):
    """One campaign. `shards` is stored per campaign so changing the default never breaks a running one."""

    campaign_id: str
    name: str = ""
    agent_id: str = ""
    partner_id: str = ""
    status: C.CampaignStatus = C.CampaignStatus.DRAFT
    version: int = 0
    shards: int = C.DEFAULT_SHARDS
    max_concurrency: int = C.DEFAULT_MAX_CONCURRENCY
    from_numbers: list[str] = Field(default_factory=list)
    max_attempts: int = C.DEFAULT_MAX_ATTEMPTS
    retry_delay_seconds: int = C.DEFAULT_RETRY_DELAY_SECONDS
    retry_max_delay_seconds: int = C.DEFAULT_RETRY_MAX_DELAY_SECONDS
    pacing_ratio: int = C.DEFAULT_PACING_RATIO
    max_call_seconds: int | None = None
    #: Most calls placed per local day (None = no limit); the day starts at midnight in `cap_timezone`.
    daily_call_cap: int | None = None
    #: When a scheduled campaign starts by itself (UTC); only used while status is `scheduled`.
    scheduled_at: datetime | None = None
    cap_timezone: str = C.DEFAULT_CAP_TIMEZONE
    purpose: str = "service"
    window_start: str | None = None
    window_end: str | None = None
    #: Hidden from the main list but fully intact; only draft/completed/stopped campaigns may be archived (spec 0094).
    archived: bool = False


class Recipient(BaseFields):
    """One recipient row. `queue_at` is set only while claimable."""

    recipient_id: str
    campaign_id: str
    phone_e164: str
    variables: dict[str, str] = Field(default_factory=dict)
    shard: int = 0
    status: C.RecipientStatus = C.RecipientStatus.PENDING
    attempt_count: int = 0
    timezone: str | None = None
    timezone_source: str = "unknown"
    consent_source: str | None = None
    consent_at: datetime | None = None
    skip_reason: str | None = None
    queue_at: datetime | None = None
    lease_token: str | None = None
    lease_until: datetime | None = None
    version: int = 0


class Attempt(BaseFields):
    """One dial attempt; `attempt_id` doubles as the carrier-side `external_ref`."""

    attempt_id: str
    recipient_id: str
    campaign_id: str
    state: C.AttemptState = C.AttemptState.RESERVED
    call_id: str | None = None
    from_did: str | None = None
    reason: str | None = None
    started_at: datetime | None = None
    partner_id: str = ""
    billing_state: C.BillingState = C.BillingState.NOT_APPLICABLE
    talk_seconds: int = 0
    charge_txn_id: str | None = None
    outcome_at: datetime | None = None
    outcome_event_id: str | None = None
    disposition: str | None = None
    disposition_version: int = 0
    raw_status: str | None = None
    hangup_cause: str | None = None
    hangup_by: str | None = None
    total_seconds: int = 0
    recording_url: str | None = None
