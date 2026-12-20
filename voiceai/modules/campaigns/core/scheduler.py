"""Pure shard and ETA math (plan 3.3, section 9). Capacity is configuration, never code."""

from __future__ import annotations

import hashlib
import math

HASH_BYTES = 8
SECONDS_PER_HOUR = 3600
HOURS_PER_DAY = 24


def shard_for(recipient_id: str, shards: int) -> int:
    """Stable shard of a recipient: same id and shard count always give the same shard."""
    if shards < 1:
        raise ValueError("shards must be >= 1")
    digest = hashlib.sha256(recipient_id.encode()).digest()[:HASH_BYTES]
    return int.from_bytes(digest, "big") % shards


def estimate_eta(
    remaining: int, concurrent_lines: int, avg_attempt_seconds: float, window_hours_per_day: float = HOURS_PER_DAY
) -> dict[str, float]:
    """Hours and calendar days to finish `remaining` recipients: remaining*secs/(lines*3600)."""
    if concurrent_lines < 1 or avg_attempt_seconds <= 0 or not 0 < window_hours_per_day <= HOURS_PER_DAY:
        raise ValueError("lines >= 1, avg seconds > 0 and 0 < window hours <= 24 required")
    hours = max(remaining, 0) * avg_attempt_seconds / (concurrent_lines * SECONDS_PER_HOUR)
    return {"dial_hours": hours, "calendar_days": math.ceil(hours / window_hours_per_day) if hours else 0}
