"""WorkerLoop end to end on in-memory stores: dispatch, completion, pause, two replicas, graceful stop."""

from __future__ import annotations

import asyncio

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.tests.world import World
from voiceai.modules.campaigns.worker.loop import WorkerLoop

RS = C.RecipientStatus


def replica(w: World, owner: str, batch: int = 5) -> WorkerLoop:
    return WorkerLoop(owner, w.campaigns, w.recipients, w.dialer(), w.leases, w.clock, w.ids, batch)


async def run_until_idle(loops: list[WorkerLoop], limit: int = 50) -> None:
    for _ in range(limit):
        if not sum([await loop.tick() for loop in loops]):
            return


async def give_up_on_silent_calls(w: World, loops: list[WorkerLoop]) -> None:
    """The fake carrier never reports; move past the deadline so unanswered calls end and the campaign can complete."""
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    await run_until_idle(loops)
    await loops[0].tick()


async def test_two_replicas_dial_everyone_once_then_complete():
    w = World(recipients=30)
    await w.seed()
    loops = [replica(w, "a"), replica(w, "b")]
    await run_until_idle(loops)
    assert len(w.trunk.calls) == len(set(w.trunk.calls)) == 30
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.RUNNING  # calls still awaiting their outcome
    await give_up_on_silent_calls(w, loops)
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.COMPLETED


async def test_campaign_completes_when_nothing_left_to_dispatch():
    w = World(recipients=6)
    await w.seed()
    loops = [replica(w, "a")]
    await run_until_idle(loops)
    await give_up_on_silent_calls(w, loops)
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.COMPLETED
    assert ("c1", None, "running", "completed") in w.campaigns.events


async def test_paused_campaign_is_not_dispatched_and_resumes():
    w = World(recipients=4, status=C.CampaignStatus.PAUSED)
    await w.seed()
    loop = replica(w, "a")
    assert await loop.tick() == 0 and not w.trunk.calls
    await w.campaigns.cas_status("c1", C.CampaignStatus.PAUSED, C.CampaignStatus.RUNNING)
    await run_until_idle([loop])
    assert len(w.trunk.calls) == 4


async def test_dead_replica_is_replaced_after_lease_expiry():
    w = World(recipients=8)
    await w.seed()
    dead = replica(w, "dead")
    _, rows = await dead._claimer("c1").claim("c1", 4, 100)
    assert rows and not w.trunk.calls
    survivor = replica(w, "live")
    assert await survivor.tick() == 0, "dead replica's shard leases still held and rows leased"
    w.clock.advance(C.LEASE_TTL_SECONDS + C.SHARD_LEASE_TTL_SECONDS + 1)
    await run_until_idle([survivor])
    assert len(w.trunk.calls) == 8


async def test_run_forever_stops_and_releases_leases():
    w = World(recipients=3)
    await w.seed()
    a, b = replica(w, "a"), replica(w, "b")
    stop = asyncio.Event()
    task = asyncio.create_task(a.run_forever(stop, 0.01))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 2)
    assert len(w.trunk.calls) == 3
    assert (await b._claimer("c1").refresh("c1", 4)) == frozenset(range(4)), "a released every shard"


async def test_drifted_counters_cannot_end_a_campaign_early():
    w = World(recipients=4)
    await w.seed()
    loop = replica(w, "a")
    await loop.tick()  # claims shards, dials a batch
    for shard in range(4):
        w.recipients._counts.setdefault(("c1", shard), {})[RS.PENDING] = 0
    await run_until_idle([loop])
    assert len(w.trunk.calls) == 4, "every recipient still dialed despite the corrupt counters"
    await give_up_on_silent_calls(w, [loop])
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.COMPLETED


async def test_periodic_reconcile_repairs_drift():
    w = World(recipients=3, status=C.CampaignStatus.PAUSED)
    await w.seed()
    w.recipients._counts.setdefault(("c1", 0), {})[RS.PENDING] = 99
    await w.campaigns.cas_status("c1", C.CampaignStatus.PAUSED, C.CampaignStatus.RUNNING)
    loop = replica(w, "a")
    for _ in range(C.RECONCILE_EVERY_TICKS):
        await loop.tick()
    assert (await w.recipients.count_by_status("c1")) == (await w.recipients.exact_counts("c1"))
