"""Worker loop: one `tick()` claims and dials every running campaign, reaps, and completes finished ones."""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field

from voiceai.common.logger import get_logger
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor
from voiceai.modules.campaigns.ports import (
    CampaignStore,
    Clock,
    IdGenerator,
    LeaseStore,
    OutcomeSource,
    RecipientStore,
)
from voiceai.modules.campaigns.worker.claimer import Claimer
from voiceai.modules.campaigns.worker.dialer import Dialer
from voiceai.modules.campaigns.worker.reaper import reap

logger: logging.Logger = get_logger(C.MODULE_NAME)
ACTIVE_STATUSES = (
    C.RecipientStatus.PENDING,
    C.RecipientStatus.LEASED,
    C.RecipientStatus.DIALING,
    C.RecipientStatus.RETRY_WAIT,
    C.RecipientStatus.AWAITING_OUTCOME,
)


@dataclass
class WorkerLoop:
    """One worker replica. Replicas share nothing but the stores and the lease store."""

    owner: str
    campaigns: CampaignStore
    recipients: RecipientStore
    dialer: Dialer
    leases: LeaseStore
    clock: Clock
    ids: IdGenerator
    claim_batch: int = C.DEFAULT_CLAIM_BATCH
    outcomes: OutcomeProcessor | None = None
    outcome_source: OutcomeSource | None = None
    _claimers: dict[str, Claimer] = field(default_factory=dict)
    _ticks: int = 0

    def _claimer(self, campaign_id: str) -> Claimer:
        if campaign_id not in self._claimers:
            self._claimers[campaign_id] = Claimer(self.owner, self.leases, self.recipients, self.clock, self.ids)
        return self._claimers[campaign_id]

    async def _start_due_scheduled(self) -> None:
        """Promote scheduled campaigns whose time has come. One compare-and-set per campaign, so replicas cannot
        both start it. Too little wallet balance pauses it with a recorded reason instead of dialing into a block."""
        for campaign in await self.campaigns.list_due_scheduled(self.clock.now()):
            affordable = await self.dialer.billing.can_afford(campaign)
            target = C.CampaignStatus.RUNNING if affordable else C.CampaignStatus.PAUSED
            if await self.campaigns.cas_status(campaign.campaign_id, C.CampaignStatus.SCHEDULED, target):
                label = C.SCHEDULED_START_EVENT if affordable else C.SCHEDULED_NO_FUNDS_EVENT
                await self.campaigns.add_event(campaign.campaign_id, None, C.CampaignStatus.SCHEDULED.value, label)

    async def tick(self) -> int:
        """Run one pass; returns how many recipients were dispatched."""
        dispatched = 0
        self._ticks += 1
        await reap(self.recipients, self.dialer.attempts, self.clock)
        if self.outcomes is not None and self._ticks % C.OUTCOME_RECONCILE_EVERY_TICKS == 0:
            await self.outcomes.reconcile(self.outcome_source)
        await self._start_due_scheduled()
        running = await self.campaigns.list_running()
        capacity = self.dialer.capacity
        allowance = await capacity.allocate(running, self.clock.now()) if capacity else {}
        if capacity:
            await capacity.refresh_lines(running)
        for campaign in running:
            claimer = self._claimer(campaign.campaign_id)
            await claimer.refresh(campaign.campaign_id, campaign.shards)
            share = len(claimer.held) / campaign.shards
            room = (
                allowance.get(campaign.campaign_id, campaign.max_concurrency) if capacity else campaign.max_concurrency
            )
            limit = min(self.claim_batch, math.ceil(room * share)) if claimer.held else 0
            token, rows = await claimer.claim(campaign.campaign_id, campaign.shards, limit) if limit else ("", [])
            if rows:
                await asyncio.gather(*(self.dialer.run_one(row, token) for row in rows))
                dispatched += len(rows)
            elif claimer.held and room > 0:
                await self._complete_if_drained(campaign.campaign_id)
            if self._ticks % C.RECONCILE_EVERY_TICKS == 0:
                await self._reconcile(campaign.campaign_id)
        return dispatched

    async def _reconcile(self, campaign_id: str) -> None:
        drift = await self.recipients.recount(campaign_id)
        if drift:
            logger.warning(
                "campaign counter drift repaired",
                extra={"campaign_id": campaign_id, "drift": {k.value: v for k, v in drift.items()}},
            )

    async def _complete_if_drained(self, campaign_id: str) -> None:
        counts = await self.recipients.count_by_status(campaign_id)
        if any(counts.get(s, 0) for s in ACTIVE_STATUSES):
            return
        # Counters say drained; confirm against ground truth once before ending the campaign.
        truth = await self.recipients.exact_counts(campaign_id)
        if any(truth.get(s, 0) for s in ACTIVE_STATUSES):
            await self._reconcile(campaign_id)
            return
        if await self.campaigns.cas_status(campaign_id, C.CampaignStatus.RUNNING, C.CampaignStatus.COMPLETED):
            await self.campaigns.add_event(
                campaign_id, None, C.CampaignStatus.RUNNING.value, C.CampaignStatus.COMPLETED.value
            )
            logger.info("campaign completed", extra={"campaign_id": campaign_id})

    async def run_forever(self, stop: asyncio.Event, poll_seconds: float) -> None:
        """Tick until `stop` is set, then release every lease (graceful shutdown)."""
        while not stop.is_set():
            try:
                busy = await self.tick()
            except Exception:  # why: one bad tick must not kill the replica; the next tick retries from stores
                logger.exception("campaign worker tick failed")
                busy = 0
            if not busy:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
                except asyncio.TimeoutError:
                    pass
        for campaign_id, claimer in self._claimers.items():
            await claimer.release_all(campaign_id)
