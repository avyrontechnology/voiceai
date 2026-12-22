"""In-memory adapters with the same compare-and-set semantics as the Mongo stores (tests, staging)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from typing import Any

from voiceai.modules.campaigns.constants import AttemptState, BillingState, CampaignStatus, RecipientStatus
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.ports import (
    AttemptSummary,
    BillingRejected,
    ChargeResult,
    Decision,
    DialAccepted,
    DialRejected,
    DialResult,
    UploadSession,
)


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

    async def list_due_scheduled(self, now: datetime) -> list[Campaign]:
        """Scheduled campaigns whose time has come."""
        return [
            c.model_copy(deep=True)
            for c in self.rows.values()
            if c.status == CampaignStatus.SCHEDULED and c.scheduled_at is not None and _utc(c.scheduled_at) <= now
        ]

    async def insert(self, campaign: Campaign) -> None:
        """Insert."""
        self.rows[campaign.campaign_id] = campaign

    async def list_for_tenant(self, tenant_id: str) -> list[Campaign]:
        """List for tenant."""
        return [c.model_copy(deep=True) for c in self.rows.values() if c.tenant_id == tenant_id]

    async def set_archived(self, campaign_id: str, allowed: frozenset[str], archived: bool) -> bool:
        """Flip the flag while the status is allowed and the flag differs."""
        row = self.rows.get(campaign_id)
        if row is None or row.status.value not in allowed or row.archived == archived:
            return False
        row.archived, row.version = archived, row.version + 1
        return True

    async def soft_delete(self, campaign_id: str, allowed: frozenset[str]) -> bool:
        """Drop the campaign row (recipients and attempts stay) while its status is allowed."""
        row = self.rows.get(campaign_id)
        if row is None or row.status.value not in allowed:
            return False
        del self.rows[campaign_id]
        return True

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


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class MemoryRecipientStore:
    """Recipient store; no await between check and write, so each CAS is atomic on one event loop.

    Keeps small indexes (phones, pending per shard, leased/dialing) so large synthetic runs stay linear.
    """

    def __init__(self) -> None:
        self.rows: dict[str, Recipient] = {}
        self._phones: set[tuple[str, str]] = set()
        self._counts: dict[tuple[str, int], dict[RecipientStatus, int]] = {}
        self._pending: dict[tuple[str, int], dict[str, None]] = {}
        self._live: dict[RecipientStatus, dict[str, None]] = {
            RecipientStatus.LEASED: {},
            RecipientStatus.DIALING: {},
            RecipientStatus.AWAITING_OUTCOME: {},
        }

    def _track(self, row: Recipient, old: RecipientStatus | None, new: RecipientStatus) -> None:
        bucket = self._counts.setdefault((row.campaign_id, row.shard), {})
        if old is not None:
            bucket[old] = bucket.get(old, 0) - 1
        bucket[new] = bucket.get(new, 0) + 1
        if old == RecipientStatus.PENDING:
            self._pending.get((row.campaign_id, row.shard), {}).pop(row.recipient_id, None)
        if old in self._live:
            self._live[old].pop(row.recipient_id, None)
        if new == RecipientStatus.PENDING:
            self._pending.setdefault((row.campaign_id, row.shard), {})[row.recipient_id] = None
        if new in self._live:
            self._live[new][row.recipient_id] = None

    async def add(self, recipient: Recipient, now: datetime) -> bool:
        """Insert unless (campaign, phone) already exists. Returns True when inserted."""
        key = (recipient.campaign_id, recipient.phone_e164)
        if key in self._phones:
            return False
        self._phones.add(key)
        recipient.queue_at = now
        self.rows[recipient.recipient_id] = recipient
        self._track(recipient, None, recipient.status)
        return True

    async def claim_batch(
        self, campaign_id: str, shards: frozenset[int], limit: int, now: datetime, token: str, lease_until: datetime
    ) -> list[Recipient]:
        """Claim batch."""
        won: list[Recipient] = []
        for shard in sorted(shards):
            for rid in self._pending.get((campaign_id, shard), {}):
                if len(won) >= limit:
                    break
                row = self.rows[rid]
                if row.queue_at is not None and row.queue_at <= now:
                    won.append(row)
        for r in won:
            self._track(r, RecipientStatus.PENDING, RecipientStatus.LEASED)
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
        self._track(row, expected, new)
        row.status, row.version = new, row.version + 1
        for key, value in fields.items():
            setattr(row, key, value)
        return True

    async def expired(self, status: RecipientStatus, now: datetime, limit: int) -> list[Recipient]:
        """Expired."""
        out: list[Recipient] = []
        for rid in self._live.get(status, {}):
            row = self.rows[rid]
            if row.lease_until and row.lease_until <= now:
                out.append(row.model_copy(deep=True))
                if len(out) >= limit:
                    break
        return out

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
        """Counts from the per-shard rollup counters."""
        totals: dict[RecipientStatus, int] = {}
        for (cid, _), bucket in self._counts.items():
            if cid == campaign_id:
                for status, n in bucket.items():
                    totals[status] = totals.get(status, 0) + n
        return {status: n for status, n in totals.items() if n}

    async def exact_counts(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Ground truth by scanning rows."""
        truth: dict[RecipientStatus, int] = {}
        for r in self.rows.values():
            if r.campaign_id == campaign_id:
                truth[r.status] = truth.get(r.status, 0) + 1
        return truth

    async def recount(self, campaign_id: str) -> dict[RecipientStatus, int]:
        """Rebuild counters from rows; return drift (counter minus truth)."""
        before = await self.count_by_status(campaign_id)
        for key in [k for k in self._counts if k[0] == campaign_id]:
            del self._counts[key]
        for r in self.rows.values():
            if r.campaign_id == campaign_id:
                bucket = self._counts.setdefault((r.campaign_id, r.shard), {})
                bucket[r.status] = bucket.get(r.status, 0) + 1
        truth = await self.exact_counts(campaign_id)
        drift = {s: before.get(s, 0) - truth.get(s, 0) for s in set(before) | set(truth)}
        return {s: d for s, d in drift.items() if d}


class MemoryAttemptStore:
    """Attempt store."""

    HOLDING = (AttemptState.RESERVED, AttemptState.ACCEPTED)

    def __init__(self) -> None:
        self.rows: dict[str, Attempt] = {}
        self._held: dict[tuple[str, str], int] = {}

    def _hold(self, row: Attempt, delta: int) -> None:
        for key in (("c", row.campaign_id), ("p", row.partner_id), ("d", row.from_did or "")):
            self._held[key] = self._held.get(key, 0) + delta

    async def insert(self, attempt: Attempt) -> None:
        """Insert."""
        if attempt.attempt_id in self.rows:
            raise ValueError("duplicate attempt_id")
        self.rows[attempt.attempt_id] = attempt
        if attempt.state in self.HOLDING:
            self._hold(attempt, 1)

    async def count_in_flight(
        self, *, campaign_id: str | None = None, partner_id: str | None = None, from_did: str | None = None
    ) -> int:
        """Slots held by `reserved`/`accepted` attempts for one key."""
        key = (
            ("c", campaign_id)
            if campaign_id is not None
            else ("p", partner_id)
            if partner_id is not None
            else ("d", from_did or "")
        )
        return self._held.get(key, 0)

    async def cas_state(self, attempt_id: str, *, expected: AttemptState, new: AttemptState, **fields: Any) -> bool:
        """Cas state."""
        row = self.rows.get(attempt_id)
        if row is None or row.state != expected:
            return False
        was = row.state in self.HOLDING
        row.state = new
        for key, value in fields.items():
            setattr(row, key, value)
        if was and new not in self.HOLDING:
            self._hold(row, -1)
        return True

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Open for recipient."""
        return [a for a in self.rows.values() if a.recipient_id == recipient_id and a.state == AttemptState.RESERVED]

    async def get(self, attempt_id: str) -> Attempt | None:
        """Get."""
        return self.rows.get(attempt_id)

    async def cas_billing(self, attempt_id: str, *, expected: BillingState, new: BillingState, **fields: Any) -> bool:
        """Cas billing."""
        row = self.rows.get(attempt_id)
        if row is None or row.billing_state != expected:
            return False
        row.billing_state = new
        for key, value in fields.items():
            setattr(row, key, value)
        return True

    async def stale(
        self, state: AttemptState, before: datetime, limit: int, after: datetime | None = None
    ) -> list[Attempt]:
        """Stale."""
        found = [
            a
            for a in self.rows.values()
            if a.state == state
            and a.started_at
            and _utc(a.started_at) < before
            and (after is None or _utc(a.started_at) > after)
        ]
        return found[:limit]

    async def summary(self, campaign_id: str) -> AttemptSummary:
        """Aggregate every attempt of the campaign."""
        out = AttemptSummary()
        for a in self.rows.values():
            if a.campaign_id != campaign_id:
                continue
            out.total += 1
            out.talk_seconds += a.talk_seconds
            for bucket, key in (
                (out.by_state, a.state.value),
                (out.by_disposition, a.disposition or "in_flight"),
                (out.by_billing, a.billing_state.value),
            ):
                bucket[key] = bucket.get(key, 0) + 1
        return out

    async def list_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Oldest first."""
        rows = [a for a in self.rows.values() if a.recipient_id == recipient_id]
        return sorted(rows, key=lambda a: a.started_at or datetime.min.replace(tzinfo=timezone.utc))

    async def billing_due(self, before: datetime, limit: int) -> list[Attempt]:
        """Billing due."""
        found = [
            a
            for a in self.rows.values()
            if a.billing_state == BillingState.PENDING and a.outcome_at and a.outcome_at < before
        ]
        return found[:limit]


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

    async def evaluate(self, campaign: Campaign, recipient: Recipient, now: datetime) -> Decision:
        """Everything is allowed in fake mode."""
        return Decision("allow")

    async def charge_call(self, *, partner_id: str, charge_ref: str, talk_seconds: int) -> ChargeResult:
        """Nothing is billed in fake mode."""
        return ChargeResult(charged=False)


class FakeWallet(AllowAll):
    """Idempotent per `charge_ref`, like console-core; can be told to fail or refuse."""

    def __init__(self) -> None:
        self.charges: dict[str, int] = {}
        self.calls = 0
        self.fail_next = 0
        self.refuse: set[str] = set()

    async def charge_call(self, *, partner_id: str, charge_ref: str, talk_seconds: int) -> ChargeResult:
        """Charge once per ref; replays return the original transaction."""
        self.calls += 1
        if self.fail_next > 0:
            self.fail_next -= 1
            raise ConnectionError("wallet unavailable")
        if partner_id in self.refuse:
            raise BillingRejected("insufficient balance")
        self.charges.setdefault(charge_ref, talk_seconds)
        return ChargeResult(charged=True, transaction_id=f"txn-{charge_ref}")


class FakeTrunk:
    """Records every placed call; can inject rejection or an unknown-result error per phone."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.reject: set[str] = set()
        self.explode: set[str] = set()
        self.reject_reason = "invalid"
        self.max_call_seconds: list[int | None] = []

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
        self.calls.append(external_ref)
        self.max_call_seconds.append(max_call_seconds)
        if to_e164 in self.explode:
            raise TimeoutError("carrier did not answer")
        if to_e164 in self.reject:
            return DialRejected(self.reject_reason)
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


class MemoryDncStore:
    """Per-tenant do-not-call list."""

    def __init__(self) -> None:
        self.rows: dict[str, set[str]] = {}

    async def add(self, tenant_id: str, phones: list[str], source: str, created_by: str | None) -> int:
        """Add; returns how many were new."""
        bucket = self.rows.setdefault(tenant_id, set())
        fresh = set(phones) - bucket
        bucket |= fresh
        return len(fresh)

    async def remove(self, tenant_id: str, phones: list[str]) -> int:
        """Remove; returns how many existed."""
        bucket = self.rows.get(tenant_id, set())
        gone = set(phones) & bucket
        bucket -= gone
        return len(gone)

    async def contains(self, tenant_id: str, phone: str) -> bool:
        """Blocked for this tenant?"""
        return phone in self.rows.get(tenant_id, ())

    async def list_page(self, tenant_id: str, after: str | None, limit: int) -> list[str]:
        """Phones after the cursor."""
        return [p for p in sorted(self.rows.get(tenant_id, ())) if after is None or p > after][:limit]


class MemoryDailyCounter:
    """Per-day call counts; no await between check and write, so `take` is atomic on one event loop."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, str], int] = {}

    async def take(self, campaign_id: str, day: str, cap: int) -> bool:
        """Take."""
        key = (campaign_id, day)
        if self.counts.get(key, 0) >= cap:
            return False
        self.counts[key] = self.counts.get(key, 0) + 1
        return True

    async def give_back(self, campaign_id: str, day: str) -> None:
        """Give back."""
        key = (campaign_id, day)
        self.counts[key] = max(self.counts.get(key, 0) - 1, 0)

    async def used(self, campaign_id: str, day: str) -> int:
        """Used."""
        return self.counts.get((campaign_id, day), 0)
