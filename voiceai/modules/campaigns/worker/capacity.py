"""Store-backed capacity: per-campaign and per-partner in-flight budgets, fair share, and the line ledger.

Caps are soft across replicas: each replica reads fresh in-flight counts and takes only its share of the budget
(held shards / total shards), so the overshoot is bounded by rounding, at most one call per replica per tick.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from voiceai.modules.campaigns.core.cap import cap_zone, local_day
from voiceai.modules.campaigns.core.capacity import pick_line, water_fill
from voiceai.modules.campaigns.models import Campaign
from voiceai.modules.campaigns.ports import AttemptStore, DailyCounter

UNLIMITED = 10**9


@dataclass
class Capacity:
    """Per-tick allowance and line assignment. `enforce=False` (fake dialer) disables every cap."""

    attempts: AttemptStore
    partner_cap: int = 200
    line_capacity: int = 5
    enforce: bool = True
    daily: DailyCounter | None = None
    _tick: int = 0
    _loads: dict[str, int] = field(default_factory=dict)

    async def allocate(self, campaigns: list[Campaign], now: datetime | None = None) -> dict[str, int]:
        """Calls each campaign may start this tick (before the replica's shard share and the claim batch).

        A campaign with a daily limit also gets no more than what is left of today's, so one that is used up
        claims nothing until its next local midnight. The dialer's atomic count is still the real guarantee."""
        self._tick += 1
        if not self.enforce:
            return {c.campaign_id: UNLIMITED for c in campaigns}
        rooms: dict[str, int] = {}
        by_partner: dict[str, list[Campaign]] = {}
        for c in campaigns:
            used = await self.attempts.count_in_flight(campaign_id=c.campaign_id)
            rooms[c.campaign_id] = max(c.max_concurrency * c.pacing_ratio - used, 0)
            if c.daily_call_cap is not None and self.daily is not None and now is not None:
                today = local_day(now, cap_zone(c.cap_timezone))
                rooms[c.campaign_id] = min(
                    rooms[c.campaign_id], max(c.daily_call_cap - await self.daily.used(c.campaign_id, today), 0)
                )
            by_partner.setdefault(c.partner_id, []).append(c)
        out: dict[str, int] = {}
        for partner, group in by_partner.items():
            budget = self.partner_cap - await self.attempts.count_in_flight(partner_id=partner)
            ids = sorted(c.campaign_id for c in group)
            shift = self._tick % len(ids)
            out.update(water_fill(budget, {i: rooms[i] for i in ids}, ids[shift:] + ids[:shift]))
        return out

    async def refresh_lines(self, campaigns: list[Campaign]) -> None:
        """Snapshot every line's in-flight load once per tick; assignments then add to the snapshot."""
        self._loads = {}
        if not self.enforce:
            return
        for line in {n for c in campaigns for n in c.from_numbers}:
            self._loads[line] = await self.attempts.count_in_flight(from_did=line)

    def acquire_line(self, campaign: Campaign) -> tuple[bool, str | None]:
        """(ok, line). A campaign with no lines needs none; with lines, `ok` is False when all are full."""
        if not campaign.from_numbers:
            return True, None
        capacity = self.line_capacity if self.enforce else UNLIMITED
        line = pick_line(campaign.from_numbers, self._loads, capacity)
        if line is None:
            return False, None
        self._loads[line] = self._loads.get(line, 0) + 1
        return True, line
