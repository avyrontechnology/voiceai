"""Shard-lease holder + batched claim loop body."""

from __future__ import annotations

from datetime import timedelta

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.models import Recipient
from voiceai.modules.campaigns.ports import Clock, IdGenerator, LeaseStore, RecipientStore


class Claimer:
    """Holds shard leases for one worker replica and claims only rows in shards it holds."""

    def __init__(
        self, owner: str, leases: LeaseStore, recipients: RecipientStore, clock: Clock, ids: IdGenerator
    ) -> None:
        self.owner, self._leases, self._recipients, self._clock, self._ids = owner, leases, recipients, clock, ids
        self.held: dict[int, int] = {}

    @staticmethod
    def key(campaign_id: str, shard: int) -> str:
        """Lease key for one campaign shard."""
        return f"campaign:{campaign_id}:shard:{shard}"

    async def refresh(self, campaign_id: str, shards: int) -> frozenset[int]:
        """Renew held shard leases and try to take free ones; returns the shards currently held."""
        for shard in range(shards):
            token = self.held.get(shard)
            key = self.key(campaign_id, shard)
            if token is not None and await self._leases.renew(key, self.owner, token, C.SHARD_LEASE_TTL_SECONDS):
                continue
            self.held.pop(shard, None)
            fresh = await self._leases.acquire(key, self.owner, C.SHARD_LEASE_TTL_SECONDS)
            if fresh is not None:
                self.held[shard] = fresh
        return frozenset(self.held)

    async def claim(self, campaign_id: str, shards: int, limit: int) -> tuple[str, list[Recipient]]:
        """Claim up to `limit` due rows from held shards. Returns (lease token, rows)."""
        held = await self.refresh(campaign_id, shards)
        now = self._clock.now()
        token = self._ids.new_id()
        rows = await self._recipients.claim_batch(
            campaign_id, held, limit, now, token, now + timedelta(seconds=C.LEASE_TTL_SECONDS)
        )
        return token, rows

    async def release_all(self, campaign_id: str) -> None:
        """Graceful shutdown: drop every held lease."""
        for shard, token in list(self.held.items()):
            await self._leases.release(self.key(campaign_id, shard), self.owner, token)
        self.held.clear()
