"""Dialer/reaper/claimer behaviour, including kill-at-every-step chaos."""

from __future__ import annotations

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import AllowAll
from voiceai.modules.campaigns.ports import Decision
from voiceai.modules.campaigns.tests.world import SHARDS, World
from voiceai.modules.campaigns.worker import dialer as D
from voiceai.modules.campaigns.worker.claimer import Claimer
from voiceai.modules.campaigns.worker.reaper import reap

RS, AS = C.RecipientStatus, C.AttemptState


class Crash(BaseException):
    """Simulates kill -9: not an Exception, so nothing in the pipeline can swallow it."""


@pytest.fixture
async def world() -> World:
    w = World()
    await w.seed()
    return w


async def drain(w: World, claimer: Claimer, dialer: D.Dialer) -> None:
    while True:
        token, rows = await claimer.claim("c1", SHARDS, 7)
        if not rows:
            return
        for r in rows:
            await dialer.run_one(r, token)


def claimer(w: World, owner: str = "w1") -> Claimer:
    return Claimer(owner, w.leases, w.recipients, w.clock, w.ids)


async def test_happy_path_dials_everyone_once(world: World):
    await drain(world, claimer(world), world.dialer())
    assert len(world.trunk.calls) == 20 == len(set(world.trunk.calls))
    assert (await world.recipients.count_by_status("c1")) == {RS.AWAITING_OUTCOME: 20}
    assert all(a.state == AS.ACCEPTED and a.call_id for a in world.attempts.rows.values())


async def test_rejection_and_unknown_are_classified(world: World):
    world.trunk.reject, world.trunk.explode = {"+919000000000"}, {"+919000000001"}
    await drain(world, claimer(world), world.dialer())
    by = {r.phone_e164: r for r in world.recipients.rows.values()}
    assert by["+919000000000"].status == RS.FAILED
    assert by["+919000000001"].status == RS.AWAITING_OUTCOME
    states = {a.recipient_id: a.state for a in world.attempts.rows.values()}
    assert states["r0"] == AS.FAILED and states["r1"] == AS.UNKNOWN


@pytest.mark.parametrize("step", [D.STEP_DIALING, D.STEP_RESERVED, D.STEP_PLACED])
async def test_kill_at_every_step_never_double_dials_or_sticks(step: str):
    w = World(recipients=12)
    await w.seed()
    crashed = {"done": False}

    async def fault(name: str) -> None:
        if name == step and not crashed["done"]:
            crashed["done"] = True
            raise Crash

    c1 = claimer(w, "w1")
    with pytest.raises(Crash):
        await drain(w, c1, w.dialer(fault))
    w.clock.advance(C.DIAL_GRACE_SECONDS + C.LEASE_TTL_SECONDS + C.SHARD_LEASE_TTL_SECONDS + 1)
    await reap(w.recipients, w.attempts, w.clock)
    await drain(w, claimer(w, "w2"), w.dialer())
    await reap(w.recipients, w.attempts, w.clock)

    counts = await w.recipients.count_by_status("c1")
    assert set(counts) == {RS.AWAITING_OUTCOME}, "nothing stuck leased/dialing/pending"
    assert counts[RS.AWAITING_OUTCOME] == 12
    assert len(w.trunk.calls) == len(set(w.trunk.calls)) <= 12, "no attempt placed twice"
    placed = {w.attempts.rows[ref].recipient_id for ref in w.trunk.calls}
    assert len(placed) == len(w.trunk.calls), "no recipient dialed twice"
    assert not any(a.state == AS.RESERVED for a in w.attempts.rows.values())


async def test_crash_after_claim_releases_for_redial_safely():
    w = World(recipients=6)
    await w.seed()
    c1 = claimer(w)
    _, rows = await c1.claim("c1", SHARDS, 100)
    assert rows and not w.trunk.calls  # claimed, then the worker dies before dialing anything
    w.clock.advance(C.LEASE_TTL_SECONDS + C.SHARD_LEASE_TTL_SECONDS + 1)
    assert (await reap(w.recipients, w.attempts, w.clock))["freed"] == len(rows)
    await drain(w, claimer(w, "w2"), w.dialer())
    assert len(w.trunk.calls) == 6


async def test_two_workers_never_claim_the_same_row():
    w = World(recipients=40)
    await w.seed()
    a, b = claimer(w, "wa"), claimer(w, "wb")
    seen: list[str] = []
    for _ in range(10):
        for c in (a, b):
            _, rows = await c.claim("c1", SHARDS, 5)
            seen += [r.recipient_id for r in rows]
    assert len(seen) == len(set(seen)) == 40
    assert set(a.held).isdisjoint(b.held)


async def test_fencing_tokens_increase_and_stale_holder_cannot_renew():
    w = World()
    a = claimer(w, "wa")
    await a.refresh("c1", SHARDS)
    old = dict(a.held)
    w.clock.advance(C.SHARD_LEASE_TTL_SECONDS + 1)
    b = claimer(w, "wb")
    await b.refresh("c1", SHARDS)
    assert all(b.held[s] > old[s] for s in old)
    assert not await w.leases.renew(Claimer.key("c1", 0), "wa", old[0], 30)
    assert await a.refresh("c1", SHARDS) == frozenset()


async def test_release_all_frees_shards_for_others():
    w = World()
    a, b = claimer(w, "wa"), claimer(w, "wb")
    await a.refresh("c1", SHARDS)
    assert await b.refresh("c1", SHARDS) == frozenset()
    await a.release_all("c1")
    assert len(await b.refresh("c1", SHARDS)) == SHARDS


@pytest.mark.parametrize("status", [C.CampaignStatus.PAUSED, C.CampaignStatus.STOPPED])
async def test_pause_or_stop_releases_without_dialing(status):
    w = World(recipients=5, status=status)
    await w.seed()
    c = claimer(w)
    token, rows = await c.claim("c1", SHARDS, 100)
    assert [await w.dialer().run_one(r, token) for r in rows] == ["released"] * len(rows)
    assert not w.trunk.calls
    assert (await w.recipients.count_by_status("c1")) == {RS.PENDING: 5}


async def test_pause_midway_then_resume_has_no_duplicates():
    w = World(recipients=12)
    await w.seed()
    c, d = claimer(w), w.dialer()
    token, rows = await c.claim("c1", SHARDS, 5)
    for i, r in enumerate(rows):
        if i == 2:
            assert await w.campaigns.cas_status("c1", C.CampaignStatus.RUNNING, C.CampaignStatus.PAUSED)
        await d.run_one(r, token)
    assert len(w.trunk.calls) == 2
    assert await w.campaigns.cas_status("c1", C.CampaignStatus.PAUSED, C.CampaignStatus.RUNNING)
    await drain(w, c, d)
    assert len(w.trunk.calls) == len(set(w.trunk.calls)) == 12


async def test_lost_lease_is_not_dialed():
    w = World(recipients=2)
    await w.seed()
    c = claimer(w)
    token, rows = await c.claim("c1", SHARDS, 2)
    w.clock.advance(C.LEASE_TTL_SECONDS + 1)
    await reap(w.recipients, w.attempts, w.clock)
    other_token, other_rows = await claimer(w, "w2").claim("c1", SHARDS, 2)
    assert await w.dialer().run_one(rows[0], token) == "lost"
    assert not w.trunk.calls


async def test_skipped_when_policy_denies():
    class Deny(AllowAll):
        async def evaluate(self, *a, **k):
            return Decision("skip", reason="test")

    w = World(recipients=3)
    await w.seed()
    d = w.dialer()
    d.compliance = Deny()
    await drain(w, claimer(w), d)
    assert not w.trunk.calls and (await w.recipients.count_by_status("c1")) == {RS.SKIPPED: 3}


async def test_billing_denied_skips_without_dialing():
    class Broke(AllowAll):
        async def can_afford(self, campaign):
            return False

    w = World(recipients=2)
    await w.seed()
    d = w.dialer()
    d.billing = Broke()
    await drain(w, claimer(w), d)
    assert not w.trunk.calls


async def test_dedupe_by_phone():
    w = World(recipients=1)
    await w.seed()
    from voiceai.modules.campaigns.models import Recipient

    dup = Recipient(recipient_id="x", campaign_id="c1", phone_e164="+919000000000")
    assert not await w.recipients.add(dup, w.clock.now())
