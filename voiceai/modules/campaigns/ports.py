"""Ports the campaign core depends on. Adapters implement them; the core imports nothing else."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from voiceai.modules.campaigns.constants import AttemptState, BillingState, CampaignStatus, RecipientStatus
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient


@dataclass(frozen=True)
class DialAccepted:
    """Carrier accepted the call."""

    call_id: str


@dataclass(frozen=True)
class DialRejected:
    """Definite rejection: the call was NOT placed."""

    reason: str


DialResult = DialAccepted | DialRejected


class Clock(Protocol):
    """Time source (fake in tests)."""

    def now(self) -> datetime:
        """Now."""


class IdGenerator(Protocol):
    """Opaque id source (fake in tests)."""

    def new_id(self) -> str:
        """New id."""


class DialProvider(Protocol):
    """Place one call. Raise on timeout/unknown: the caller treats that as `unknown`, never retries."""

    async def place_call(
        self,
        *,
        to_e164: str,
        from_did: str | None,
        external_ref: str,
        agent_id: str,
        partner_id: str,
        max_call_seconds: int | None = None,
    ) -> DialResult:
        """Place call."""
        ...


class CampaignStore(Protocol):
    """Campaign reads the worker needs (fresh on every call)."""

    async def get(self, campaign_id: str) -> Campaign | None:
        """Get."""

    async def cas_status(self, campaign_id: str, expected: CampaignStatus, new: CampaignStatus) -> bool:
        """Cas status."""

    async def list_running(self) -> list[Campaign]:
        """Campaigns currently `running` (all tenants; worker use only)."""
        ...

    async def list_due_scheduled(self, now: datetime) -> list[Campaign]:
        """Campaigns `scheduled` whose start time has come (all tenants; worker use only)."""
        ...

    async def insert(self, campaign: Campaign) -> None:
        """Insert."""

    async def list_for_tenant(self, tenant_id: str) -> list[Campaign]:
        """List for tenant."""

    async def add_event(self, campaign_id: str, actor: str | None, old: str, new: str) -> None:
        """Add event."""

    async def set_archived(self, campaign_id: str, allowed: frozenset[str], archived: bool) -> bool:
        """Flip `archived` only while the status is in `allowed`; False when it changed, is gone, or is already so."""
        ...

    async def soft_delete(self, campaign_id: str, allowed: frozenset[str]) -> bool:
        """Soft delete only while the status is in `allowed` (compare-and-set); False when it changed or is gone."""
        ...


class RecipientStore(Protocol):
    """Recipient persistence; every mutation is a compare-and-set, never read-modify-write."""

    async def claim_batch(
        self, campaign_id: str, shards: frozenset[int], limit: int, now: datetime, token: str, lease_until: datetime
    ) -> list[Recipient]:
        """Claim batch."""
        ...

    async def get(self, recipient_id: str) -> Recipient | None:
        """Get."""

    async def cas(
        self,
        recipient_id: str,
        *,
        expected: RecipientStatus,
        token: str | None,
        new: RecipientStatus,
        **fields: Any,
    ) -> bool:
        """Cas."""
        ...

    async def expired(self, status: RecipientStatus, now: datetime, limit: int) -> list[Recipient]:
        """Expired."""

    async def count_by_status(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Fast per-status counts from the per-shard rollup counters."""

    async def exact_counts(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Ground-truth counts by scanning the recipient rows (slow; drift checks only)."""

    async def recount(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Rewrite the counters from ground truth; returns drift (counter minus truth) for non-zero statuses."""

    async def add(self, recipient: Recipient, now: datetime) -> bool:
        """Add."""

    async def list_page(
        self, campaign_id: str, status: RecipientStatus | None, after: str | None, limit: int
    ) -> list[Recipient]:
        """List page."""
        ...


@dataclass
class AttemptSummary:
    """Attempt aggregates for the report, straight from stored rows."""

    total: int = 0
    by_state: dict[str, int] = field(default_factory=dict)
    by_disposition: dict[str, int] = field(default_factory=dict)
    by_billing: dict[str, int] = field(default_factory=dict)
    talk_seconds: int = 0


class AttemptStore(Protocol):
    """Attempt persistence."""

    async def insert(self, attempt: Attempt) -> None:
        """Insert."""

    async def cas_state(self, attempt_id: str, *, expected: AttemptState, new: AttemptState, **fields: Any) -> bool:
        """Cas state."""

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Open for recipient."""

    async def get(self, attempt_id: str) -> Attempt | None:
        """Get."""

    async def cas_billing(self, attempt_id: str, *, expected: BillingState, new: BillingState, **fields: Any) -> bool:
        """Compare-and-set the money state of an attempt."""

    async def stale(
        self, state: AttemptState, before: datetime, limit: int, after: datetime | None = None
    ) -> list[Attempt]:
        """Attempts in `state` started before `before` (and after `after`, when given): the reconciler's work list."""

    async def count_in_flight(
        self, *, campaign_id: str | None = None, partner_id: str | None = None, from_did: str | None = None
    ) -> int:
        """Attempts still holding a call slot (`reserved` or `accepted`), filtered by exactly one key."""

    async def summary(self, campaign_id: str) -> AttemptSummary:
        """Ground-truth aggregation of every attempt of the campaign."""

    async def list_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Every attempt of one recipient, oldest first."""

    async def billing_due(self, before: datetime, limit: int) -> list[Attempt]:
        """Answered attempts whose charge is still `pending`, resolved before `before`."""


class LeaseStore(Protocol):
    """Shard leases with fencing tokens (Redis SET NX PX in production)."""

    async def acquire(self, key: str, owner: str, ttl_seconds: int) -> int | None:
        """Acquire."""

    async def renew(self, key: str, owner: str, token: int, ttl_seconds: int) -> bool:
        """Renew."""

    async def release(self, key: str, owner: str, token: int) -> None:
        """Release."""


@dataclass(frozen=True)
class ChargeResult:
    """What console-core did with a charge: `charged` False means nothing was billable (no transaction)."""

    charged: bool
    transaction_id: str | None = None


class BillingRejected(Exception):
    """Definite, non-retryable billing refusal (no wallet, insufficient balance)."""


class BillingPort(Protocol):
    """Pre-dial affordability plus the idempotent per-call charge."""

    async def can_afford(self, campaign: Campaign) -> bool:
        """Can afford."""

    async def charge_call(self, *, partner_id: str, charge_ref: str, talk_seconds: int) -> ChargeResult:
        """Charge once per `charge_ref` (replays return the original). Raise BillingRejected or any other error."""


@dataclass(frozen=True)
class OutcomeReport:
    """A call's final result as reported by the carrier side."""

    state: AttemptState
    talk_seconds: int = 0
    detail: dict[str, str | int] = field(default_factory=dict)


class OutcomeSource(Protocol):
    """Pull path for outcomes the webhook never delivered (the reconciler's carrier lookup)."""

    async def fetch(self, attempt: Attempt) -> OutcomeReport | None:
        """The final outcome, or None when the carrier cannot tell yet."""


@dataclass(frozen=True)
class Decision:
    """Dial-time verdict. `defer` re-queues the recipient at `until`; `dnc`/`skip` finish it with `reason`."""

    kind: Literal["allow", "defer", "dnc", "skip"]
    until: datetime | None = None
    reason: str | None = None


class DailyCounter(Protocol):
    """Calls placed per campaign per local day, for the daily call cap."""

    async def take(self, campaign_id: str, day: str, cap: int) -> bool:
        """Count one more call today when that stays within `cap`; False (nothing counted) when the day is full.

        Atomic across workers: two workers asking for the last slot cannot both get it.
        """

    async def give_back(self, campaign_id: str, day: str) -> None:
        """Undo one `take` for a call that was never placed (never below zero)."""

    async def used(self, campaign_id: str, day: str) -> int:
        """Calls counted for this campaign on this day."""


class DncStore(Protocol):
    """Per-tenant do-not-call list. Numbers are E.164; a tenant never sees another tenant's entries."""

    async def add(self, tenant_id: str, phones: list[str], source: str, created_by: str | None) -> int:
        """Add; returns how many were new."""

    async def remove(self, tenant_id: str, phones: list[str]) -> int:
        """Remove; returns how many existed."""

    async def contains(self, tenant_id: str, phone: str) -> bool:
        """Is this number blocked for the tenant."""

    async def list_page(self, tenant_id: str, after: str | None, limit: int) -> list[str]:
        """Phones after the cursor, ascending."""


class CompliancePolicy(Protocol):
    """Dial-time gate (DNC, consent, calling window); re-evaluated right before every trunk call."""

    async def evaluate(self, campaign: Campaign, recipient: Recipient, now: datetime) -> Decision:
        """Decide."""


@dataclass
class UploadSession:
    """Resumable upload checkpoint: byte offset, text carry, parse position and running counts."""

    upload_id: str
    campaign_id: str
    offset: int = 0
    tail: bytes = b""
    carry: str = ""
    header: list[str] | None = None
    line: int = 0
    accepted: int = 0
    duplicates: int = 0
    invalid: int = 0
    errors: list[tuple[int, str]] | None = None
    done: bool = False


class UploadStore(Protocol):
    """Holds upload checkpoints (temporary storage now, S3 or similar later)."""

    async def create(self, session: UploadSession) -> None:
        """Create."""

    async def get(self, upload_id: str) -> UploadSession | None:
        """Get."""

    async def save(self, session: UploadSession) -> None:
        """Save."""


class PartnerResolver(Protocol):
    """Maps a voiceai tenant to its console partner id (tenant slug == partner id, spec 0083)."""

    async def partner_for_tenant(self, tenant_id: str) -> str | None:
        """Partner id for the tenant, or None when it is not a partner tenant."""
