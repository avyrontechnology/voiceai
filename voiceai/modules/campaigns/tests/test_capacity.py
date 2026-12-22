"""Throughput: fair share, in-flight caps, line limits and the trunk circuit breaker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import FakeWallet
from voiceai.modules.campaigns.core.capacity import CircuitBreaker, pick_line, water_fill
from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor
from voiceai.modules.campaigns.models import Campaign
from voiceai.modules.campaigns.ports import OutcomeReport
from voiceai.modules.campaigns.tests.world import World
from voiceai.modules.campaigns.worker.capacity import Capacity
from voiceai.modules.campaigns.worker.claimer import Claimer
from voiceai.modules.campaigns.worker.loop import WorkerLoop

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_water_fill_is_equal_share_bounded_by_room_and_budget():
    assert water_fill(10, {"a": 100, "b": 100}, ["a", "b"]) == {"a": 5, "b": 5}
    assert water_fill(10, {"a": 2, "b": 100}, ["a", "b"]) == {"a": 2, "b": 8}, "a small campaign is never starved"
    assert water_fill(3, {"a": 100, "b": 100}, ["a", "b"]) == {"a": 2, "b": 1}
    assert water_fill(3, {"a": 100, "b": 100}, ["b", "a"]) == {"a": 1, "b": 2}, "rotation moves the remainder"
    assert water_fill(0, {"a": 5}, ["a"]) == {"a": 0} and water_fill(-4, {"a": 5}, ["a"]) == {"a": 0}
    assert water_fill(50, {"a": 0, "b": 3}, ["a", "b"]) == {"a": 0, "b": 3}


def test_pick_line_prefers_least_loaded_and_respects_capacity():
    assert pick_line(["x", "y"], {"x": 2, "y": 1}, 5) == "y"
    assert pick_line(["x", "y"], {"x": 5, "y": 5}, 5) is None
    assert pick_line(["x", "y"], {"x": 5}, 5) == "y"
    assert pick_line([], {}, 5) is None


def test_breaker_opens_probes_once_and_closes_on_success():
    b = CircuitBreaker(threshold=3, cooldown=timedelta(seconds=30))
    for _ in range(2):
        b.failure(NOW)
    assert b.allows(NOW)
    b.failure(NOW)
    assert not b.allows(NOW + timedelta(seconds=29))
    assert b.allows(NOW + timedelta(seconds=31)) and not b.allows(NOW + timedelta(seconds=31)), "one probe at a time"
    b.failure(NOW + timedelta(seconds=31))  # failed probe re-opens
    assert not b.allows(NOW + timedelta(seconds=40))
    assert b.allows(NOW + timedelta(seconds=62))
    b.success()
    assert b.allows(NOW + timedelta(seconds=62)) and b.failures == 0


def loop_for(w: World, **cap) -> tuple[WorkerLoop, Capacity]:
    capacity = Capacity(w.attempts, **cap)
    d = w.dialer()
    d.capacity = capacity
    return WorkerLoop("w1", w.campaigns, w.recipients, d, w.leases, w.clock, w.ids, 50), capacity


async def run(loop: WorkerLoop, ticks: int = 30) -> None:
    for _ in range(ticks):
        await loop.tick()


async def test_campaign_in_flight_never_exceeds_max_concurrency_and_resumes_when_calls_end():
    w = World(recipients=40)
    w.campaigns.rows["c1"].max_concurrency = 6
    await w.seed()
    loop, _ = loop_for(w, partner_cap=1000, line_capacity=1000)
    await run(loop)
    assert await w.attempts.count_in_flight(campaign_id="c1") == 6 == len(w.trunk.calls)
    proc = OutcomeProcessor(w.attempts, w.recipients, w.campaigns, FakeWallet(), w.clock)
    for a in list(w.attempts.rows.values())[:4]:
        await proc.apply(a.attempt_id, OutcomeReport(C.AttemptState.ANSWERED, 5), "e")
    await run(loop)
    assert await w.attempts.count_in_flight(campaign_id="c1") == 6 and len(w.trunk.calls) == 10


async def test_partner_cap_is_shared_fairly_and_a_small_campaign_is_not_starved():
    w = World(recipients=60)
    big = w.campaigns.rows["c1"]
    big.max_concurrency = 100
    small = Campaign(
        campaign_id="c2",
        status=C.CampaignStatus.RUNNING,
        shards=4,
        tenant_id="t1",
        partner_id="p-1",
        max_concurrency=100,
    )
    w.campaigns.rows["c2"] = small
    await w.seed()
    from voiceai.modules.campaigns.core.scheduler import shard_for
    from voiceai.modules.campaigns.models import Recipient

    for i in range(5):
        await w.recipients.add(
            Recipient(
                recipient_id=f"s{i}",
                campaign_id="c2",
                phone_e164=f"+9180000{i:05d}",
                shard=shard_for(f"s{i}", 4),
                tenant_id="t1",
            ),
            w.clock.now(),
        )
    loop, _ = loop_for(w, partner_cap=10, line_capacity=1000)
    await run(loop)
    assert await w.attempts.count_in_flight(partner_id="p-1") <= 10
    assert await w.attempts.count_in_flight(campaign_id="c2") == 5, "the 5-row campaign got its share immediately"
    assert await w.attempts.count_in_flight(campaign_id="c1") == 5


async def test_two_partners_do_not_share_a_budget():
    w = World(recipients=30)
    w.campaigns.rows["c1"].max_concurrency = 100
    other = Campaign(
        campaign_id="c9",
        status=C.CampaignStatus.RUNNING,
        shards=4,
        tenant_id="t2",
        partner_id="p-2",
        max_concurrency=100,
    )
    w.campaigns.rows["c9"] = other
    cap = Capacity(w.attempts, partner_cap=4)
    got = await cap.allocate(list(w.campaigns.rows.values()))
    assert got == {"c1": 4, "c9": 4}


async def test_lines_never_exceed_their_capacity_and_waiting_recipients_are_not_burned():
    w = World(recipients=12)
    w.campaigns.rows["c1"].from_numbers = ["+917900000001", "+917900000002"]
    await w.seed()
    loop, _ = loop_for(w, partner_cap=1000, line_capacity=2)
    await run(loop)
    assert len(w.trunk.calls) == 4
    for line in w.campaigns.rows["c1"].from_numbers:
        assert await w.attempts.count_in_flight(from_did=line) == 2
    waiting = [r for r in w.recipients.rows.values() if r.status == C.RecipientStatus.PENDING]
    assert len(waiting) == 8 and all(r.attempt_count == 0 for r in waiting), (
        "no attempt consumed while waiting for a line"
    )
    assert all(r.queue_at and r.queue_at > w.clock.now() for r in waiting)


async def test_breaker_holds_dispatch_without_consuming_attempts_then_recovers():
    w = World(recipients=20)
    await w.seed()
    w.trunk.explode = {r.phone_e164 for r in w.recipients.rows.values()}
    loop, _ = loop_for(w, partner_cap=1000, line_capacity=1000)
    loop.dialer.breaker = CircuitBreaker(threshold=3, cooldown=timedelta(seconds=30))
    await run(loop, 5)
    placed = len(w.trunk.calls)
    assert placed <= 3 + 1, "breaker opened after the threshold"
    held = [r for r in w.recipients.rows.values() if r.status == C.RecipientStatus.PENDING]
    assert held and all(r.attempt_count == 0 for r in held)
    w.trunk.explode = set()
    w.clock.advance(40)
    await run(loop, 10)
    assert len(w.trunk.calls) > placed and loop.dialer.breaker.failures == 0


async def test_pacing_ratio_multiplies_the_in_flight_allowance_but_the_partner_cap_still_holds():
    w = World(recipients=40)
    w.campaigns.rows["c1"].max_concurrency = 6
    w.campaigns.rows["c1"].pacing_ratio = 3
    await w.seed()
    loop, _ = loop_for(w, partner_cap=1000, line_capacity=1000)
    await run(loop)
    assert await w.attempts.count_in_flight(campaign_id="c1") == 18
    capped = World(recipients=40)
    capped.campaigns.rows["c1"].max_concurrency = 6
    capped.campaigns.rows["c1"].pacing_ratio = 3
    await capped.seed()
    loop, _ = loop_for(capped, partner_cap=10, line_capacity=1000)
    await run(loop)
    assert await capped.attempts.count_in_flight(campaign_id="c1") == 10


async def test_default_pacing_ratio_is_one_and_the_call_cap_reaches_the_dial_provider():
    w = World(recipients=3)
    w.campaigns.rows["c1"].max_call_seconds = 120
    await w.seed()
    assert w.campaigns.rows["c1"].pacing_ratio == 1
    loop, _ = loop_for(w, partner_cap=1000, line_capacity=1000)
    await run(loop)
    assert w.trunk.max_call_seconds == [120, 120, 120]
