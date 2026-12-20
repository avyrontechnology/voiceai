"""Shared fixtures: an in-memory world with N recipients across shards."""

from __future__ import annotations

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import (
    AllowAll,
    FakeTrunk,
    ManualClock,
    MemoryAttemptStore,
    MemoryCampaignStore,
    MemoryLeaseStore,
    MemoryRecipientStore,
    SequentialIds,
)
from voiceai.modules.campaigns.core.scheduler import shard_for
from voiceai.modules.campaigns.models import Campaign, Recipient
from voiceai.modules.campaigns.worker.dialer import Dialer

SHARDS = 4


class World:
    def __init__(self, recipients: int = 20, status: C.CampaignStatus = C.CampaignStatus.RUNNING) -> None:
        self.clock, self.trunk = ManualClock(), FakeTrunk()
        self.campaigns, self.recipients = MemoryCampaignStore(), MemoryRecipientStore()
        self.attempts, self.leases = MemoryAttemptStore(), MemoryLeaseStore(self.clock)
        self.ids = SequentialIds("a")
        self.campaigns.rows["c1"] = Campaign(
            campaign_id="c1", status=status, shards=SHARDS, tenant_id="t1", partner_id="p-1"
        )
        self.n = recipients

    async def seed(self) -> None:
        for i in range(self.n):
            rid = f"r{i}"
            await self.recipients.add(
                Recipient(
                    recipient_id=rid,
                    campaign_id="c1",
                    phone_e164=f"+9190000{i:05d}",
                    shard=shard_for(rid, SHARDS),
                    tenant_id="t1",
                ),
                self.clock.now(),
            )

    def dialer(self, fault=None) -> Dialer:
        stub = AllowAll()
        d = Dialer(self.campaigns, self.recipients, self.attempts, self.trunk, stub, stub, self.clock, self.ids)
        if fault:
            d.fault = fault
        return d
