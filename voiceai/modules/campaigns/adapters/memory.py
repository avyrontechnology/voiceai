"""In-memory adapters with the same compare-and-set semantics as the Mongo stores (tests, staging)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from typing import Any

from voiceai.modules.campaigns.constants import AttemptState, CampaignStatus, RecipientStatus
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.ports import DialAccepted, DialRejected, DialResult, UploadSession


class ManualClock:
    """Clock advanced by hand."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self) -> datetime:
        """Now."""
        return self._now

    def advance(self, seconds: float) -> None:
        """Advance."""
        self._now += timedelta(seconds=seconds)


class SequentialIds:
    """Deterministic ids."""

    def __init__(self, prefix: str = "id") -> None:
        self._n = itertools.count(1)
        self._prefix = prefix

    def new_id(self) -> str:
        """New id."""
        return f"{self._prefix}-{next(self._n)}"


class MemoryCampaignStore:
    """Campaign CAS store."""

    def __init__(self) -> None:
        self.rows: dict[str, Campaign] = {}
        self.events: list[tuple[str, str | None, str, str]] = []

    async def get(self, campaign_id: str) -> Campaign | None:
        """Get."""
        row = self.rows.get(campaign_id)
        return row.model_copy(deep=True) if row else None

    async def list_running(self) -> list[Campaign]:
        """Campaigns currently running."""
        return [c.model_copy(deep=True) for c in self.rows.values() if c.status == CampaignStatus.RUNNING]

    async def insert(self, campaign: Campaign) -> None:
        """Insert."""
        self.rows[campaign.campaign_id] = campaign

    async def list_for_tenant(self, tenant_id: str) -> list[Campaign]:
        """List for tenant."""
        return [c.model_copy(deep=True) for c in self.rows.values() if c.tenant_id == tenant_id]

    async def add_event(self, campaign_id: str, actor: str | None, old: str, new: str) -> None:
        """Add event."""
        self.events.append((campaign_id, actor, old, new))

    async def cas_status(self, campaign_id: str, expected: CampaignStatus, new: CampaignStatus) -> bool:
        """Cas status."""
        row = self.rows.get(campaign_id)
        if row is None or row.status != expected:
            return False
        row.status, row.version = new, row.version + 1
        return True


class MemoryRecipientStore:
    """Recipient store; no await between check and write, so each CAS is atomic on one event loop."""

    def __init__(self) -> None:
        self.rows: dict[str, Recipient] = {}

    async def add(self, recipient: Recipient, now: datetime) -> bool:
        """Insert unless (campaign, phone) already exists. Returns True when inserted."""
        if any(
            r.campaign_id == recipient.campaign_id and r.phone_e164 == recipient.phone_e164 for r in self.rows.values()
        ):
            return False
        recipient.queue_at = now
        self.rows[recipient.recipient_id] = recipient
        return True

    async def claim_batch(
        self, campaign_id: str, shards: frozenset[int], limit: int, now: datetime, token: str, lease_until: datetime
    ) -> list[Recipient]:
        """Claim batch."""
        due = [
            r
            for r in self.rows.values()
            if r.campaign_id == campaign_id
            and r.status == RecipientStatus.PENDING
            and r.shard in shards
            and r.queue_at is not None
            and r.queue_at <= now
        ]
        due.sort(key=lambda r: (r.queue_at, r.recipient_id))
        won = due[:limit]
        for r in won:
            r.status, r.lease_token, r.lease_until, r.queue_at = RecipientStatus.LEASED, token, lease_until, None
            r.version += 1
        return [r.model_copy(deep=True) for r in won]

    async def get(self, recipient_id: str) -> Recipient | None:
        """Get."""
        row = self.rows.get(recipient_id)
        return row.model_copy(deep=True) if row else None

    async def cas(
        self, recipient_id: str, *, expected: RecipientStatus, token: str | None, new: RecipientStatus, **fields: Any
    ) -> bool:
        """Cas."""
        row = self.rows.get(recipient_id)
        if row is None or row.status != expected or (token is not None and row.lease_token != token):
            return False
        row.status, row.version = new, row.version + 1
        for key, value in fields.items():
            setattr(row, key, value)
        return True

    async def expired(self, status: RecipientStatus, now: datetime, limit: int) -> list[Recipient]:
        """Expired."""
        rows = [r for r in self.rows.values() if r.status == status and r.lease_until and r.lease_until <= now]
        return [r.model_copy(deep=True) for r in rows[:limit]]

    async def list_page(
        self, campaign_id: str, status: RecipientStatus | None, after: str | None, limit: int
    ) -> list[Recipient]:
        """List page."""
        rows = sorted(
            (r for r in self.rows.values() if r.campaign_id == campaign_id and (status is None or r.status == status)),
            key=lambda r: r.recipient_id,
        )
        rows = [r for r in rows if after is None or r.recipient_id > after]
        return [r.model_copy(deep=True) for r in rows[:limit]]

    async def count_by_status(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Count by status."""
        counts: dict[RecipientStatus, int] = {}
        for r in self.rows.values():
            if r.campaign_id == campaign_id:
                counts[r.status] = counts.get(r.status, 0) + 1
        return counts


class MemoryAttemptStore:
    """Attempt store."""

    def __init__(self) -> None:
        self.rows: dict[str, Attempt] = {}

    async def insert(self, attempt: Attempt) -> None:
        """Insert."""
        if attempt.attempt_id in self.rows:
            raise ValueError("duplicate attempt_id")
        self.rows[attempt.attempt_id] = attempt

    async def cas_state(self, attempt_id: str, *, expected: AttemptState, new: AttemptState, **fields: Any) -> bool:
        """Cas state."""
        row = self.rows.get(attempt_id)
        if row is None or row.state != expected:
            return False
        row.state = new
        for key, value in fields.items():
            setattr(row, key, value)
        return True

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Open for recipient."""
        return [a for a in self.rows.values() if a.recipient_id == recipient_id and a.state == AttemptState.RESERVED]


class MemoryLeaseStore:
    """Shard leases with fencing tokens and expiry driven by an injected clock."""

    def __init__(self, clock: ManualClock) -> None:
        self._clock = clock
        self._held: dict[str, tuple[str, int, datetime]] = {}
        self._fence = itertools.count(1)

    async def acquire(self, key: str, owner: str, ttl_seconds: int) -> int | None:
        """Acquire."""
        held = self._held.get(key)
        if held and held[2] > self._clock.now() and held[0] != owner:
            return None
        token = next(self._fence)
        self._held[key] = (owner, token, self._clock.now() + timedelta(seconds=ttl_seconds))
        return token

    async def renew(self, key: str, owner: str, token: int, ttl_seconds: int) -> bool:
        """Renew."""
        held = self._held.get(key)
        if not held or held[0] != owner or held[1] != token or held[2] <= self._clock.now():
            return False
        self._held[key] = (owner, token, self._clock.now() + timedelta(seconds=ttl_seconds))
        return True

    async def release(self, key: str, owner: str, token: int) -> None:
        """Release."""
        held = self._held.get(key)
        if held and held[0] == owner and held[1] == token:
            del self._held[key]


class AllowAll:
    """Phase-1 stubs for `BillingPort` and `CompliancePolicy`."""

    async def can_afford(self, campaign: Campaign) -> bool:
        """Can afford."""
        return True

    async def allows(self, campaign: Campaign, recipient: Recipient, now: datetime) -> bool:
        """Allows."""
        return True


class FakeTrunk:
    """Records every placed call; can inject rejection or an unknown-result error per phone."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.reject: set[str] = set()
        self.explode: set[str] = set()

    async def place_call(self, *, to_e164: str, from_did: str | None, external_ref: str, agent_id: str) -> DialResult:
        """Place call."""
        self.calls.append(external_ref)
        if to_e164 in self.explode:
            raise TimeoutError("carrier did not answer")
        if to_e164 in self.reject:
            return DialRejected("busy_rejected")
        return DialAccepted(call_id=f"call-{external_ref}")


class MemoryUploadStore:
    """Upload checkpoints in memory."""

    def __init__(self) -> None:
        self.rows: dict[str, UploadSession] = {}

    async def create(self, session: UploadSession) -> None:
        """Create."""
        self.rows[session.upload_id] = session

    async def get(self, upload_id: str) -> UploadSession | None:
        """Get."""
        return self.rows.get(upload_id)

    async def save(self, session: UploadSession) -> None:
        """Save."""
        self.rows[session.upload_id] = session
