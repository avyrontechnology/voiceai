"""Reaper: frees stuck leases and resolves dials that may have reached the carrier (never redials them)."""

from __future__ import annotations

from datetime import timedelta

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.ports import AttemptStore, Clock, RecipientStore

REAP_BATCH = 500


async def reap(recipients: RecipientStore, attempts: AttemptStore, clock: Clock) -> dict[str, int]:
    """`leased` past TTL -> pending (no dial happened). `dialing` past grace -> unknown + awaiting_outcome.
    `awaiting_outcome` past its deadline -> failed (`no_outcome`), never redialed."""
    now = clock.now()
    freed = unknown = gave_up = 0
    for row in await recipients.expired(C.RecipientStatus.LEASED, now, REAP_BATCH):
        if await recipients.cas(
            row.recipient_id,
            expected=C.RecipientStatus.LEASED,
            token=row.lease_token,
            new=C.RecipientStatus.PENDING,
            queue_at=now,
            lease_token=None,
            lease_until=None,
        ):
            freed += 1
    for row in await recipients.expired(C.RecipientStatus.DIALING, now, REAP_BATCH):
        for attempt in await attempts.open_for_recipient(row.recipient_id):
            await attempts.cas_state(attempt.attempt_id, expected=C.AttemptState.RESERVED, new=C.AttemptState.UNKNOWN)
        if await recipients.cas(
            row.recipient_id,
            expected=C.RecipientStatus.DIALING,
            token=row.lease_token,
            new=C.RecipientStatus.AWAITING_OUTCOME,
            lease_until=now + timedelta(minutes=C.GIVE_UP_AFTER_MINUTES),
        ):
            unknown += 1
    for row in await recipients.expired(C.RecipientStatus.AWAITING_OUTCOME, now, REAP_BATCH):
        # No result by the deadline: end it without a redial. A late webhook can still correct it (outcomes.apply).
        if await recipients.cas(
            row.recipient_id,
            expected=C.RecipientStatus.AWAITING_OUTCOME,
            token=None,
            new=C.RecipientStatus.FAILED,
            lease_until=None,
            skip_reason=C.NO_OUTCOME_REASON,
        ):
            gave_up += 1
    return {"freed": freed, "unknown": unknown, "gave_up": gave_up}
