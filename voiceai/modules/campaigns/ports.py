"""Ports the campaign core depends on. Adapters implement them; the core imports nothing else."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from voiceai.modules.campaigns.constants import AttemptState, CampaignStatus, RecipientStatus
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

    async def place_call(self, *, to_e164: str, from_did: str | None, external_ref: str, agent_id: str) -> DialResult:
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

    async def insert(self, campaign: Campaign) -> None:
        """Insert."""

    async def list_for_tenant(self, tenant_id: str) -> list[Campaign]:
        """List for tenant."""

    async def add_event(self, campaign_id: str, actor: str | None, old: str, new: str) -> None:
        """Add event."""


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


class AttemptStore(Protocol):
    """Attempt persistence."""

    async def insert(self, attempt: Attempt) -> None:
        """Insert."""

    async def cas_state(self, attempt_id: str, *, expected: AttemptState, new: AttemptState, **fields: Any) -> bool:
        """Cas state."""

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Open for recipient."""


class LeaseStore(Protocol):
    """Shard leases with fencing tokens (Redis SET NX PX in production)."""

    async def acquire(self, key: str, owner: str, ttl_seconds: int) -> int | None:
        """Acquire."""

    async def renew(self, key: str, owner: str, token: int, ttl_seconds: int) -> bool:
        """Renew."""

    async def release(self, key: str, owner: str, token: int) -> None:
        """Release."""


class BillingPort(Protocol):
    """Pre-dial affordability (real in Phase 2; allow-all stub until then)."""

    async def can_afford(self, campaign: Campaign) -> bool:
        """Can afford."""


class CompliancePolicy(Protocol):
    """Dial-time gate (real in Phase 4; allow-all stub until then)."""

    async def allows(self, campaign: Campaign, recipient: Recipient, now: datetime) -> bool:
        """Allows."""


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
