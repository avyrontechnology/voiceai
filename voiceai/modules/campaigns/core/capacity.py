"""Pure capacity math: fair share across a partner's campaigns, line choice, and the trunk circuit breaker."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


def water_fill(budget: int, rooms: dict[str, int], order: list[str]) -> dict[str, int]:
    """Split `budget` across campaigns without exceeding any `room`; equal shares, leftovers go round-robin.

    `order` is rotated by the caller each tick so the remainder is not always won by the same campaign.
    """
    got = {cid: 0 for cid in rooms}
    active = [cid for cid in order if rooms.get(cid, 0) > 0]
    remaining = max(budget, 0)
    while remaining > 0 and active:
        share = max(remaining // len(active), 1)
        still: list[str] = []
        for cid in active:
            give = min(share, rooms[cid] - got[cid], remaining)
            got[cid] += give
            remaining -= give
            if got[cid] < rooms[cid]:
                still.append(cid)
            if remaining == 0:
                break
        active = still
    return got


def pick_line(lines: list[str], loads: dict[str, int], capacity: int) -> str | None:
    """Least-loaded line with spare capacity (ties broken by list order); None when every line is full."""
    best: str | None = None
    for line in lines:
        load = loads.get(line, 0)
        if load < capacity and (best is None or load < loads.get(best, 0)):
            best = line
    return best


@dataclass
class CircuitBreaker:
    """Opens after `threshold` consecutive trunk failures; after `cooldown` lets one probe call through."""

    threshold: int = 5
    cooldown: timedelta = timedelta(seconds=30)
    failures: int = 0
    open_until: datetime | None = None
    probing: bool = field(default=False)

    def allows(self, now: datetime) -> bool:
        """May a call go out right now?"""
        if self.open_until is None:
            return True
        if now < self.open_until or self.probing:
            return False
        self.probing = True
        return True

    def retry_at(self, now: datetime) -> datetime:
        """When a held recipient should be tried again."""
        return max(self.open_until or now, now) + timedelta(seconds=1)

    def success(self) -> None:
        """The trunk answered (accepted or definitely rejected): close."""
        self.failures, self.open_until, self.probing = 0, None, False

    def failure(self, now: datetime) -> None:
        """The trunk failed ambiguously: count it, open at the threshold (a failed probe re-opens)."""
        self.failures += 1
        if self.probing or self.failures >= self.threshold:
            self.open_until, self.probing = now + self.cooldown, False
