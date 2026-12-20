"""Reaper: frees stuck leases and resolves dials that may have reached the carrier (never redials them)."""

from __future__ import annotations

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.ports import AttemptStore, Clock, RecipientStore

REAP_BATCH = 500


async def reap(recipients: RecipientStore, attempts: AttemptStore, clock: Clock) -> dict[str, int]:
    """`leased` past TTL -> pending (no dial happened). `dialing` past grace -> unknown + awaiting_outcome."""
    now = clock.now()
    freed = unknown = 0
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
            lease_until=None,
        ):
            unknown += 1
    return {"freed": freed, "unknown": unknown}
