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
    FAILED = "failed"
    UNKNOWN = "unknown"
