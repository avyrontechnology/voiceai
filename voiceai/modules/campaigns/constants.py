"""Campaigns module constants (spec 0084). No inline literals elsewhere in the module."""

from __future__ import annotations

from enum import Enum

MODULE_NAME = "campaigns"
FLAG_NAME = "campaigns_v2_enabled"

DEFAULT_SHARDS = 64
DEFAULT_CLAIM_BATCH = 200
DEFAULT_MAX_CONCURRENCY = 20
LEASE_TTL_SECONDS = 60
DIAL_GRACE_SECONDS = 120
SHARD_LEASE_TTL_SECONDS = 30
INGEST_CHUNK_ROWS = 5000
MAX_PHONE_DIGITS = 15
MIN_PHONE_DIGITS = 8
DEFAULT_COUNTRY_CODE = "91"
MAX_VARIABLE_LENGTH = 500
MAX_VARIABLES = 30
MAX_ERROR_ROWS = 1000
PHONE_COLUMN = "phone"
INJECTION_PREFIXES = "=+-@\t\r"


class CampaignStatus(str, Enum):
    """Campaign lifecycle (plan 3.2)."""

    DRAFT = "draft"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    PAUSED = "paused"
    BLOCKED_NO_FUNDS = "blocked_no_funds"
    COMPLETED = "completed"
    STOPPED = "stopped"


class RecipientStatus(str, Enum):
    """Recipient lifecycle. `awaiting_outcome` is never auto-redialed."""

    PENDING = "pending"
    LEASED = "leased"
    DIALING = "dialing"
    AWAITING_OUTCOME = "awaiting_outcome"
    ANSWERED = "answered"
    RETRY_WAIT = "retry_wait"
    FAILED = "failed"
    DNC = "dnc"
    EXHAUSTED = "exhausted"
    SKIPPED = "skipped"


class AttemptState(str, Enum):
    """One dial attempt. `unknown` means the carrier may have been called: never redial."""

    RESERVED = "reserved"
    ACCEPTED = "accepted"
    ANSWERED = "answered"
    MISSED = "missed"
    FAILED = "failed"
    UNKNOWN = "unknown"


class BillingState(str, Enum):
    """Money state of an attempt. Only answered calls with talk time are ever `pending`."""

    NOT_APPLICABLE = "not_applicable"
    PENDING = "pending"
    CHARGED = "charged"
    FAILED = "failed"


CAMPAIGNS_TAG = "campaigns"
CAMPAIGNS_PATH = "/campaigns"
CAMPAIGN_ITEM_PATH = "/campaigns/{campaign_id}"
RECIPIENTS_PATH = "/campaigns/{campaign_id}/recipients"
UPLOADS_PATH = "/campaigns/{campaign_id}/recipients/uploads"
UPLOAD_ITEM_PATH = "/campaigns/{campaign_id}/recipients/uploads/{upload_id}"
IMPORT_LEAD_LISTS_PATH = "/campaigns/{campaign_id}/recipients/lead-lists"
UPLOAD_COMPLETE_PATH = "/campaigns/{campaign_id}/recipients/uploads/{upload_id}/complete"
ARCHIVE_PATH = "/campaigns/{campaign_id}/archive"
UNARCHIVE_PATH = "/campaigns/{campaign_id}/unarchive"
RETRY_FAILED_PATH = "/campaigns/{campaign_id}/retry-failed"
ACTION_PATH = "/campaigns/{campaign_id}/{action}"
#: Statuses a campaign may be deleted from; a live one must be stopped first (spec 0093).
DELETABLE_STATUSES = frozenset({"draft", "completed", "stopped"})
RETRYABLE_STATUSES = frozenset({"completed", "stopped"})
RETRY_PAGE_SIZE = 500
RETRY_NAME_SUFFIX = " (retry)"
SCOPE_PLATFORM_READ = "platform:read"
SCOPE_PLATFORM_WRITE = "platform:write"
SCOPE_REQUIRED_TEMPLATE = "Requires scope {scope}"
AUTHORIZATION_HEADER = "Authorization"
WILDCARD = "*"
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_RECIPIENTS_PER_CAMPAIGN = 50_000_000
MAX_SHARDS = 1024
MAX_CONCURRENCY = 10_000
DEFAULT_PACING_RATIO = 1
MAX_PACING_RATIO = 5
MAX_CALL_SECONDS_LIMIT = 3600
MIN_CALL_SECONDS = 10
#: Most calls a campaign may be limited to per day, and the zone whose midnight starts a new day.
MAX_DAILY_CALL_CAP = 100_000
DEFAULT_CAP_TIMEZONE = "Asia/Kolkata"
DAILY_CAP_HOLD = "daily_cap"
MAX_NAME_LENGTH = 200
UTF8_TAIL_BYTES = 3
ACTIONS = ("start", "pause", "resume", "stop", "schedule", "unschedule")
#: Event labels written when a scheduled campaign is promoted by the worker.
SCHEDULED_START_EVENT = "running"
SCHEDULED_NO_FUNDS_EVENT = "paused:no_funds_at_schedule"
NOT_FOUND_MESSAGE = "Campaign not found"
DISABLED_MESSAGE = "Not found"
UNAVAILABLE_MESSAGE = "Campaign storage is not available on this deployment yet"

RECONCILE_EVERY_TICKS = 300

EXTERNAL_REF_MAX = 64
NO_PARTNER_MESSAGE = "This account is not linked to a partner, so campaigns cannot be billed"

OUTCOMES_PATH = CAMPAIGNS_PATH + "/outcomes"
SIGNATURE_HEADER = "X-Talko-Signature"
EVENT_ID_HEADER = "X-Talko-Event-Id"
OUTCOME_TOLERANCE_SECONDS = 300
OUTCOME_BODY_MAX_BYTES = 256 * 1024
#: Carrier status -> outcome. One row per status; anything not listed is a failed call. Keys are normalized
#: (lower case, spaces and hyphens as `_`). A new carrier status is a new row, never a code change.
STATUS_OUTCOMES = {
    "missed": "missed",
    "no_answer": "missed",
    "noanswer": "missed",
    "not_answered": "missed",
    "busy": "missed",
    "cancelled": "missed",
    "canceled": "missed",
    "failed": "failed",
    "congestion": "failed",
    "channel_unavailable": "failed",
    "facility_rejected": "failed",
}
#: Statuses a call passes through before it is final. Seen this long after the dial, the call is given up on.
IN_PROGRESS_STATUSES = frozenset({"initiated", "in_progress", "connected", "not_connected", "ringing"})
STUCK_AFTER_MINUTES = 30
NO_OUTCOME_REASON = "no_outcome"
RECONCILE_AFTER_MINUTES = 15
GIVE_UP_AFTER_MINUTES = 6 * 60
CHARGE_RETRY_SECONDS = 60
SIGNATURE_MESSAGE = "Invalid webhook signature"
BAD_OUTCOME_MESSAGE = "Unreadable outcome payload"
DEFERRED_MESSAGE = "Dial still in flight; retry shortly"
OUTCOME_RECONCILE_EVERY_TICKS = 30

RETRY_JITTER = 0.2
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SECONDS = 1800
DEFAULT_RETRY_MAX_DELAY_SECONDS = 86_400
MAX_ATTEMPTS_LIMIT = 10
MIN_RETRY_DELAY_SECONDS = 60
#: Definite trunk refusals worth another try; auth/invalid/forbidden are never retried.
RETRYABLE_REJECTIONS = frozenset({"busy", "busy_rejected", "trunk_unavailable"})

DEFAULT_POLICY_PACK = "IN-2026-12"
PURPOSE_PROMOTIONAL = "promotional"
PURPOSES = ("promotional", "transactional", "service")
SKIP_DNC = "dnc"
SKIP_CONSENT = "consent"
SKIP_UNSUPPORTED_COUNTRY = "unsupported_country"
SKIP_NO_WINDOW = "no_calling_window"
DNC_PATH = "/campaigns/dnc"
MAX_DNC_BATCH = 1000
#: Most lead lists one import may name.
MAX_IMPORT_LISTS = 20
COMPLIANCE_COLUMNS = ("timezone", "consent_source", "consent_at")
HHMM_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"
SKIP_NO_TENANT = "no_tenant"
LINE_WAIT_SECONDS = 5
DEFAULT_PARTNER_MAX_CONCURRENCY = 200
DEFAULT_LINE_CAPACITY = 5
DISPOSITION_VERSION = 1
REPORT_PATH = "/campaigns/{campaign_id}/report"
TIMELINE_PATH = "/campaigns/{campaign_id}/recipients/{recipient_id}/timeline"
MAX_RAW_FIELD = 256
