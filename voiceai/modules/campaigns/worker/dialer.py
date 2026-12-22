"""Dial pipeline for one claimed recipient (plan 3.5, Phase-1 subset). One bounded try, never retried inline."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.cap import cap_zone, local_day, next_day_start
from voiceai.modules.campaigns.core.capacity import CircuitBreaker
from voiceai.modules.campaigns.core.retry import Unit, park_for_retry, unit_random
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.ports import (
    AttemptStore,
    BillingPort,
    CampaignStore,
    Clock,
    CompliancePolicy,
    DailyCounter,
    Decision,
    DialAccepted,
    DialProvider,
    IdGenerator,
    RecipientStore,
)
from voiceai.modules.campaigns.worker.capacity import Capacity

FaultHook = Callable[[str], Awaitable[None]]
STEP_DIALING = "after_dialing"
STEP_RESERVED = "after_reserved"
STEP_PLACED = "after_placed"


async def _no_fault(step: str) -> None:
    return None


@dataclass
class Dialer:
    """Everything the pipeline needs, injected. `fault` lets tests crash between steps."""

    campaigns: CampaignStore
    recipients: RecipientStore
    attempts: AttemptStore
    trunk: DialProvider
    billing: BillingPort
    compliance: CompliancePolicy
    clock: Clock
    ids: IdGenerator
    fault: FaultHook = _no_fault
    unit: Unit = unit_random
    capacity: Capacity | None = None
    daily: DailyCounter | None = None
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)

    async def run_one(self, recipient: Recipient, token: str) -> str:
        """Returns the outcome label: released|deferred|withheld|held|no_line|dialed|rejected|unknown|lost."""
        from datetime import timedelta

        campaign = await self.campaigns.get(recipient.campaign_id)
        now = self.clock.now()
        pending, leased = C.RecipientStatus.PENDING, C.RecipientStatus.LEASED
        if campaign is None or campaign.status != C.CampaignStatus.RUNNING:
            ok = await self.recipients.cas(
                recipient.recipient_id,
                expected=leased,
                token=token,
                new=pending,
                queue_at=now,
                lease_token=None,
                lease_until=None,
            )
            return "released" if ok else "lost"
        if not await self.billing.can_afford(campaign):
            ok = await self.recipients.cas(
                recipient.recipient_id, expected=leased, token=token, new=C.RecipientStatus.SKIPPED, lease_until=None
            )
            return "released" if ok else "lost"
        decision = await self.compliance.evaluate(campaign, recipient, now)
        if decision.kind != "allow":
            return await self._withheld(recipient, token, decision)
        if not self.breaker.allows(now):
            return await self._hold(recipient, token, self.breaker.retry_at(now), "held")
        allowed, day = await self._take_daily_slot(campaign, now)  # `day` is set only when a slot was counted
        if not allowed:
            return await self._hold(
                recipient, token, next_day_start(now, cap_zone(campaign.cap_timezone)), C.DAILY_CAP_HOLD
            )
        ok_line, from_did = self.capacity.acquire_line(campaign) if self.capacity else (True, None)
        if not ok_line:
            await self._give_back_slot(campaign, day)
            return await self._hold(recipient, token, now + timedelta(seconds=C.LINE_WAIT_SECONDS), "no_line")
        if self.capacity is None and campaign.from_numbers:
            from_did = campaign.from_numbers[recipient.shard % len(campaign.from_numbers)]
        grace = now + timedelta(seconds=C.DIAL_GRACE_SECONDS)
        if not await self.recipients.cas(
            recipient.recipient_id,
            expected=leased,
            token=token,
            new=C.RecipientStatus.DIALING,
            lease_until=grace,
            attempt_count=recipient.attempt_count + 1,
        ):
            await self._give_back_slot(campaign, day)
            return "lost"
        await self.fault(STEP_DIALING)
        attempt = Attempt(
            attempt_id=self.ids.new_id(),
            recipient_id=recipient.recipient_id,
            campaign_id=recipient.campaign_id,
            started_at=now,
            partner_id=campaign.partner_id,
            from_did=from_did,
        )
        await self.attempts.insert(attempt)
        await self.fault(STEP_RESERVED)
        try:
            result = await self.trunk.place_call(
                to_e164=recipient.phone_e164,
                from_did=from_did,
                external_ref=attempt.attempt_id,
                agent_id=campaign.agent_id,
                partner_id=campaign.partner_id,
                max_call_seconds=campaign.max_call_seconds,
            )
        except Exception:  # why: any error after the call may have left means the carrier might have dialed
            self.breaker.failure(self.clock.now())
            await self._finish(
                attempt,
                recipient,
                C.AttemptState.UNKNOWN,
                C.RecipientStatus.AWAITING_OUTCOME,
                token,
                disposition="unknown",
            )
            return "unknown"
        self.breaker.success()
        await self.fault(STEP_PLACED)
        if isinstance(result, DialAccepted):
            await self._finish(
                attempt,
                recipient,
                C.AttemptState.ACCEPTED,
                C.RecipientStatus.AWAITING_OUTCOME,
                token,
                call_id=result.call_id,
            )
            return "dialed"
        await self._give_back_slot(campaign, day)  # the carrier refused: no call was placed, so it does not count
        if result.reason in C.RETRYABLE_REJECTIONS:
            await self.attempts.cas_state(
                attempt.attempt_id,
                expected=C.AttemptState.RESERVED,
                new=C.AttemptState.FAILED,
                reason=result.reason,
                disposition="failed_trunk",
            )
            await park_for_retry(
                self.recipients,
                recipient.recipient_id,
                expected=C.RecipientStatus.DIALING,
                token=token,
                campaign=campaign,
                attempts_used=recipient.attempt_count + 1,
                now=self.clock.now(),
                unit=self.unit(),
            )
            return "rejected"
        await self._finish(
            attempt,
            recipient,
            C.AttemptState.FAILED,
            C.RecipientStatus.FAILED,
            token,
            reason=result.reason,
            disposition="rejected",
        )
        return "rejected"

    async def _take_daily_slot(self, campaign: Campaign, now: datetime) -> tuple[bool, str | None]:
        """Count this call against today's limit: `(True, day)` when counted, `(True, None)` when the campaign has
        no limit, `(False, None)` when today is full. One atomic step, so workers cannot overshoot together."""
        if campaign.daily_call_cap is None or self.daily is None:
            return True, None
        day = local_day(now, cap_zone(campaign.cap_timezone))
        if await self.daily.take(campaign.campaign_id, day, campaign.daily_call_cap):
            return True, day
        return False, None

    async def _give_back_slot(self, campaign: Campaign, day: str | None) -> None:
        """Return a counted slot for a call that was never placed. An unknown dial result is never returned."""
        if day and self.daily is not None:
            await self.daily.give_back(campaign.campaign_id, day)

    async def _hold(self, recipient: Recipient, token: str, until: datetime, label: str) -> str:
        """Capacity said wait (trunk breaker open / no free line): back to pending, no attempt consumed."""
        ok = await self.recipients.cas(
            recipient.recipient_id,
            expected=C.RecipientStatus.LEASED,
            token=token,
            new=C.RecipientStatus.PENDING,
            queue_at=until,
            lease_token=None,
            lease_until=None,
        )
        return label if ok else "lost"

    async def _withheld(self, recipient: Recipient, token: str, decision: Decision) -> str:
        """Compliance said no: re-queue until the window opens, or finish the recipient as dnc/skipped."""
        leased = C.RecipientStatus.LEASED
        if decision.kind == "defer":
            ok = await self.recipients.cas(
                recipient.recipient_id,
                expected=leased,
                token=token,
                new=C.RecipientStatus.PENDING,
                queue_at=decision.until,
                lease_token=None,
                lease_until=None,
            )
            return "deferred" if ok else "lost"
        status = C.RecipientStatus.DNC if decision.kind == "dnc" else C.RecipientStatus.SKIPPED
        ok = await self.recipients.cas(
            recipient.recipient_id,
            expected=leased,
            token=token,
            new=status,
            lease_until=None,
            skip_reason=decision.reason,
        )
        return "withheld" if ok else "lost"

    async def _finish(
        self,
        attempt: Attempt,
        recipient: Recipient,
        state: C.AttemptState,
        rec_status: C.RecipientStatus,
        token: str,
        **fields: str,
    ) -> None:
        await self.attempts.cas_state(attempt.attempt_id, expected=C.AttemptState.RESERVED, new=state, **fields)
        deadline = self.clock.now() + timedelta(minutes=C.GIVE_UP_AFTER_MINUTES)
        await self.recipients.cas(
            recipient.recipient_id,
            expected=C.RecipientStatus.DIALING,
            token=token,
            new=rec_status,
            lease_until=deadline if rec_status == C.RecipientStatus.AWAITING_OUTCOME else None,
        )
