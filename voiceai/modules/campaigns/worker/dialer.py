"""Dial pipeline for one claimed recipient (plan 3.5, Phase-1 subset). One bounded try, never retried inline."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.retry import Unit, park_for_retry, unit_random
from voiceai.modules.campaigns.models import Attempt, Recipient
from voiceai.modules.campaigns.ports import (
    AttemptStore,
    BillingPort,
    CampaignStore,
    Clock,
    CompliancePolicy,
    DialAccepted,
    DialProvider,
    IdGenerator,
    RecipientStore,
)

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

    async def run_one(self, recipient: Recipient, token: str) -> str:
        """Returns the outcome label: released|dialed|rejected|unknown|lost."""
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
        if not await self.billing.can_afford(campaign) or not await self.compliance.allows(campaign, recipient, now):
            ok = await self.recipients.cas(
                recipient.recipient_id, expected=leased, token=token, new=C.RecipientStatus.SKIPPED, lease_until=None
            )
            return "released" if ok else "lost"
        grace = now + timedelta(seconds=C.DIAL_GRACE_SECONDS)
        if not await self.recipients.cas(
            recipient.recipient_id,
            expected=leased,
            token=token,
            new=C.RecipientStatus.DIALING,
            lease_until=grace,
            attempt_count=recipient.attempt_count + 1,
        ):
            return "lost"
        await self.fault(STEP_DIALING)
        from_did = (
            campaign.from_numbers[recipient.shard % len(campaign.from_numbers)] if campaign.from_numbers else None
        )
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
            )
        except Exception:  # why: any error after the call may have left means the carrier might have dialed
            await self._finish(attempt, recipient, C.AttemptState.UNKNOWN, C.RecipientStatus.AWAITING_OUTCOME, token)
            return "unknown"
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
        if result.reason in C.RETRYABLE_REJECTIONS:
            await self.attempts.cas_state(
                attempt.attempt_id, expected=C.AttemptState.RESERVED, new=C.AttemptState.FAILED, reason=result.reason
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
            attempt, recipient, C.AttemptState.FAILED, C.RecipientStatus.FAILED, token, reason=result.reason
        )
        return "rejected"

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
        await self.recipients.cas(
            recipient.recipient_id, expected=C.RecipientStatus.DIALING, token=token, new=rec_status, lease_until=None
        )
