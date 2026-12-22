"""Retry policy: pure delay math plus the one CAS that parks a recipient for its next attempt.

A recipient waiting to be retried is `pending` with a future `queue_at` (so the claim index, the rollup counters
and campaign completion all keep working unchanged); "retrying" is derived as `pending` with `attempt_count > 0`.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.models import Campaign
from voiceai.modules.campaigns.ports import RecipientStore

Unit = Callable[[], float]


def unit_random() -> float:
    """Jitter source in [0, 1); not security-sensitive."""
    return random.random()  # noqa: S311


def retry_delay(campaign: Campaign, attempts_used: int, unit: float) -> timedelta:
    """Exponential backoff with +-`RETRY_JITTER` jitter, capped at the campaign's max delay."""
    base = campaign.retry_delay_seconds * (2 ** max(attempts_used - 1, 0))
    capped = min(base, campaign.retry_max_delay_seconds)
    jitter = 1 + C.RETRY_JITTER * (2 * unit - 1)
    return timedelta(seconds=max(1.0, min(capped * jitter, campaign.retry_max_delay_seconds)))


async def park_for_retry(
    recipients: RecipientStore,
    recipient_id: str,
    *,
    expected: C.RecipientStatus,
    token: str | None,
    campaign: Campaign,
    attempts_used: int,
    now: datetime,
    unit: float,
) -> C.RecipientStatus | None:
    """Move the recipient to its next attempt (`pending`, due later) or to `exhausted`; None when the CAS lost."""
    if attempts_used >= campaign.max_attempts:
        won = await recipients.cas(
            recipient_id,
            expected=expected,
            token=token,
            new=C.RecipientStatus.EXHAUSTED,
            lease_until=None,
            skip_reason=None,
        )
        return C.RecipientStatus.EXHAUSTED if won else None
    won = await recipients.cas(
        recipient_id,
        expected=expected,
        token=token,
        new=C.RecipientStatus.PENDING,
        queue_at=now + retry_delay(campaign, attempts_used, unit),
        lease_token=None,
        lease_until=None,
        skip_reason=None,
    )
    return C.RecipientStatus.PENDING if won else None
