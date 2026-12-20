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

    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    """Opaque id source (fake in tests)."""

    def new_id(self) -> str: ...


class DialProvider(Protocol):
    """Place one call. Raise on timeout/unknown: the caller treats that as `unknown`, never retries."""

    async def place_call(
        self, *, to_e164: str, from_did: str | None, external_ref: str, agent_id: str
    ) -> DialResult: ...


class CampaignStore(Protocol):
    """Campaign reads the worker needs (fresh on every call)."""

    async def get(self, campaign_id: str) -> Campaign | None: ...

    async def cas_status(self, campaign_id: str, expected: CampaignStatus, new: CampaignStatus) -> bool: ...


class RecipientStore(Protocol):
    """Recipient persistence; every mutation is a compare-and-set, never read-modify-write."""

    async def claim_batch(
        self, campaign_id: str, shards: frozenset[int], limit: int, now: datetime, token: str, lease_until: datetime
    ) -> list[Recipient]: ...

    async def get(self, recipient_id: str) -> Recipient | None: ...

    async def cas(
        self,
        recipient_id: str,
        *,
        expected: RecipientStatus,
        token: str | None,
        new: RecipientStatus,
        **fields: Any,
    ) -> bool: ...

    async def expired(self, status: RecipientStatus, now: datetime, limit: int) -> list[Recipient]: ...

    async def count_by_status(self, campaign_id: str) -> dict[RecipientStatus, int]: ...


class AttemptStore(Protocol):
    """Attempt persistence."""

    async def insert(self, attempt: Attempt) -> None: ...

    async def cas_state(self, attempt_id: str, *, expected: AttemptState, new: AttemptState, **fields: Any) -> bool: ...

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]: ...


class LeaseStore(Protocol):
    """Shard leases with fencing tokens (Redis SET NX PX in production)."""

    async def acquire(self, key: str, owner: str, ttl_seconds: int) -> int | None: ...

    async def renew(self, key: str, owner: str, token: int, ttl_seconds: int) -> bool: ...

    async def release(self, key: str, owner: str, token: int) -> None: ...


class BillingPort(Protocol):
    """Pre-dial affordability (real in Phase 2; allow-all stub until then)."""

    async def can_afford(self, campaign: Campaign) -> bool: ...


class CompliancePolicy(Protocol):
    """Dial-time gate (real in Phase 4; allow-all stub until then)."""

    async def allows(self, campaign: Campaign, recipient: Recipient, now: datetime) -> bool: ...
