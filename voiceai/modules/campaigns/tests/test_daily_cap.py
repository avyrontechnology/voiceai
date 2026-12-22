"""Daily call cap (spec 0104): the day boundary, the atomic count, give-backs, reset, allocation and the API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import MemoryDailyCounter
from voiceai.modules.campaigns.adapters.mongo import MongoDailyCounter
from voiceai.modules.campaigns.core.cap import cap_zone, local_day, next_day_start
from voiceai.modules.campaigns.schemas import CampaignCreate
from voiceai.modules.campaigns.tests.test_controller import BODY, P, client
from voiceai.modules.campaigns.tests.world import World
from voiceai.modules.campaigns.worker.capacity import Capacity
from voiceai.modules.campaigns.worker.loop import WorkerLoop

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


# ---- the day boundary (pure) ----


def test_a_day_ends_at_local_midnight_not_utc_midnight():
    just_before = datetime(2026, 1, 1, 18, 29, tzinfo=UTC)  # 23:59 in India
    just_after = datetime(2026, 1, 1, 18, 30, tzinfo=UTC)  # 00:00 next day in India
    assert local_day(just_before, IST) == "2026-01-01"
    assert local_day(just_after, IST) == "2026-01-02"


def test_the_next_day_starts_at_the_next_local_midnight_expressed_in_utc():
    assert next_day_start(datetime(2026, 1, 1, 5, 0, tzinfo=UTC), IST) == datetime(2026, 1, 1, 18, 30, tzinfo=UTC)
    # exactly at midnight the next day is a full day away, never "now"
    at_midnight = datetime(2026, 1, 1, 18, 30, tzinfo=UTC)
    assert next_day_start(at_midnight, IST) == datetime(2026, 1, 2, 18, 30, tzinfo=UTC)


def test_the_boundary_follows_daylight_saving_in_zones_that_have_it():
    new_york = ZoneInfo("America/New_York")
    before_shift = datetime(2026, 3, 8, 3, 0, tzinfo=UTC)  # evening of Mar 7 in New York, clocks move on Mar 8
    nxt = next_day_start(before_shift, new_york)
    assert nxt.astimezone(new_york).hour == 0 and nxt.astimezone(new_york).day == 8
    assert nxt > before_shift


def test_a_naive_time_is_read_as_utc_and_an_unknown_zone_falls_back_to_the_default():
    assert local_day(datetime(2026, 1, 1, 18, 30), IST) == "2026-01-02"
    assert cap_zone("Mars/Base") == IST


# ---- the request ----


def test_the_limit_must_be_a_sane_number_and_the_zone_a_real_one():
    CampaignCreate(name="x", agent_id="a", daily_call_cap=1)
    CampaignCreate(name="x", agent_id="a", daily_call_cap=C.MAX_DAILY_CALL_CAP)
    assert CampaignCreate(name="x", agent_id="a").daily_call_cap is None
    assert CampaignCreate(name="x", agent_id="a").cap_timezone == "Asia/Kolkata"
    for bad in (0, -5, C.MAX_DAILY_CALL_CAP + 1):
        with pytest.raises(ValidationError):
            CampaignCreate(name="x", agent_id="a", daily_call_cap=bad)
    with pytest.raises(ValidationError):
        CampaignCreate(name="x", agent_id="a", cap_timezone="Mars/Base")
    assert CampaignCreate(name="x", agent_id="a", cap_timezone="America/New_York").cap_timezone == "America/New_York"


async def test_the_api_accepts_and_returns_the_limit_and_rejects_bad_ones():
    c = client()
    made = await c.post(P, json={**BODY, "daily_call_cap": 250, "cap_timezone": "Asia/Dubai"})
    assert made.status_code == 201, made.text
    data = made.json()["data"]
    assert (data["daily_call_cap"], data["cap_timezone"], data["daily_calls_today"]) == (250, "Asia/Dubai", 0)
    plain = (await c.post(P, json=BODY)).json()["data"]
    assert (plain["daily_call_cap"], plain["daily_calls_today"]) == (None, None)
    assert (await c.post(P, json={**BODY, "daily_call_cap": 0})).status_code == 422
    assert (await c.post(P, json={**BODY, "cap_timezone": "Mars/Base"})).status_code == 422


# ---- the dialer ----


def capped(w: World, cap: int | None, zone: str = "Asia/Kolkata"):
    campaign = w.campaigns.rows["c1"]
    campaign.daily_call_cap, campaign.cap_timezone = cap, zone
    daily = MemoryDailyCounter()
    dialer = w.dialer()
    dialer.daily = daily
    return dialer, daily


async def dial_all(w: World, dialer) -> list[str]:
    """Dial every recipient as if each had just been claimed by a worker (leased with a token)."""
    labels = []
    for recipient in list(w.recipients.rows.values()):
        recipient.status, recipient.lease_token = C.RecipientStatus.LEASED, "tok"
        labels.append(await dialer.run_one(recipient, "tok"))
    return labels


async def test_calls_stop_at_the_limit_and_the_rest_wait_for_the_next_local_midnight():
    w = World(recipients=5)
    await w.seed()
    dialer, daily = capped(w, 3)
    labels = await dial_all(w, dialer)
    assert labels.count("dialed") == 3 and labels.count(C.DAILY_CAP_HOLD) == 2
    assert len(w.trunk.calls) == 3
    day = local_day(w.clock.now(), IST)
    assert await daily.used("c1", day) == 3
    waiting = [r for r in w.recipients.rows.values() if r.status == C.RecipientStatus.PENDING]
    assert len(waiting) == 2
    assert all(r.queue_at == next_day_start(w.clock.now(), IST) and r.attempt_count == 0 for r in waiting)


async def test_a_campaign_without_a_limit_is_never_counted():
    w = World(recipients=4)
    await w.seed()
    dialer, daily = capped(w, None)
    labels = await dial_all(w, dialer)
    assert labels.count("dialed") == 4 and daily.counts == {}


async def test_the_limit_resets_at_midnight_and_waiting_recipients_dial_again():
    w = World(recipients=4)
    await w.seed()
    dialer, daily = capped(w, 2)
    first = await dial_all(w, dialer)
    assert first.count("dialed") == 2
    w.clock.advance(24 * 3600)  # past the next local midnight
    held = [r for r in w.recipients.rows.values() if r.status == C.RecipientStatus.PENDING]
    assert len(held) == 2 and all(r.queue_at <= w.clock.now() for r in held)
    again = []
    for r in held:
        r.status, r.lease_token = C.RecipientStatus.LEASED, "tok"
        again.append(await dialer.run_one(r, "tok"))
    assert again == ["dialed", "dialed"]
    assert await daily.used("c1", local_day(w.clock.now(), IST)) == 2


async def test_a_refused_call_hands_its_slot_back_but_an_unknown_result_keeps_it():
    w = World(recipients=3)
    await w.seed()
    dialer, daily = capped(w, 10)
    phones = [r.phone_e164 for r in w.recipients.rows.values()]
    w.trunk.reject, w.trunk.explode = {phones[0]}, {phones[1]}
    labels = await dial_all(w, dialer)
    assert sorted(labels) == ["dialed", "rejected", "unknown"]
    # refused (not placed) is returned; dialed and unknown (might have been placed) stay counted
    assert await daily.used("c1", local_day(w.clock.now(), IST)) == 2


async def test_a_call_held_for_lack_of_a_line_does_not_use_up_the_limit():
    w = World(recipients=2)
    await w.seed()
    w.campaigns.rows["c1"].from_numbers = ["L1"]
    dialer, daily = capped(w, 5)
    dialer.capacity = Capacity(w.attempts, partner_cap=100, line_capacity=1, daily=daily)
    dialer.capacity._loads = {"L1": 1}  # the only line is full
    labels = await dial_all(w, dialer)
    assert labels == ["no_line", "no_line"]
    assert await daily.used("c1", local_day(w.clock.now(), IST)) == 0


async def test_many_workers_racing_for_the_last_slots_never_exceed_the_limit():
    w = World(recipients=40)
    await w.seed()
    dialer, daily = capped(w, 7)
    rows = list(w.recipients.rows.values())
    for r in rows:
        r.status, r.lease_token = C.RecipientStatus.LEASED, "tok"
    labels = await asyncio.gather(*(dialer.run_one(r, "tok") for r in rows))
    assert labels.count("dialed") == 7 and len(w.trunk.calls) == 7
    assert await daily.used("c1", local_day(w.clock.now(), IST)) == 7


async def test_a_campaign_over_its_limit_claims_nothing_until_the_day_turns():
    w = World(recipients=30)
    await w.seed()
    dialer, daily = capped(w, 4)
    capacity = Capacity(w.attempts, partner_cap=1000, line_capacity=1000, daily=daily)
    dialer.capacity = capacity
    loop = WorkerLoop("w1", w.campaigns, w.recipients, dialer, w.leases, w.clock, w.ids, 50)
    for _ in range(8):
        await loop.tick()
    assert len(w.trunk.calls) == 4  # exactly the limit, and the rest were never even leased and parked
    untouched = [
        r for r in w.recipients.rows.values() if r.status == C.RecipientStatus.PENDING and r.queue_at is not None
    ]
    assert len(untouched) == 26 and all(r.attempt_count == 0 for r in untouched)
    # never claimed: still due now, not parked until tomorrow by a dial that was refused one by one
    assert all(r.queue_at <= w.clock.now() for r in untouched)
    w.clock.advance(24 * 3600)
    for _ in range(8):
        await loop.tick()
    assert len(w.trunk.calls) == 8  # a new day, a new allowance


async def test_allocation_never_offers_more_than_what_is_left_today():
    w = World(recipients=1)
    daily = MemoryDailyCounter()
    campaign = w.campaigns.rows["c1"]
    campaign.max_concurrency, campaign.daily_call_cap = 50, 10
    capacity = Capacity(w.attempts, partner_cap=1000, line_capacity=1000, daily=daily)
    day = local_day(w.clock.now(), IST)
    assert (await capacity.allocate([campaign], w.clock.now()))["c1"] == 10
    for _ in range(7):
        await daily.take("c1", day, 10)
    assert (await capacity.allocate([campaign], w.clock.now()))["c1"] == 3
    for _ in range(3):
        await daily.take("c1", day, 10)
    assert (await capacity.allocate([campaign], w.clock.now()))["c1"] == 0
    campaign.daily_call_cap = None
    assert (await capacity.allocate([campaign], w.clock.now()))["c1"] == 50


# ---- the counter ----


async def test_the_memory_counter_takes_up_to_the_cap_and_never_gives_back_below_zero():
    counter = MemoryDailyCounter()
    assert [await counter.take("c", "d", 2) for _ in range(3)] == [True, True, False]
    await counter.give_back("c", "d")
    assert await counter.used("c", "d") == 1
    await counter.give_back("c", "d")
    await counter.give_back("c", "d")
    assert await counter.used("c", "d") == 0
    assert await counter.take("c", "other-day", 1) and await counter.take("other", "d", 1)


class _FakeMongoCollection:
    """Mimics the three calls the adapter makes, following Mongo's rules for a conditional upsert."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], int] = {}

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        key = (query["campaign_id"], query["day"])
        below = query.get("count", {}).get("$lt")
        above = query.get("count", {}).get("$gt")
        delta = update["$inc"]["count"]
        current = self.rows.get(key)
        if current is not None and (below is None or current < below) and (above is None or current > above):
            self.rows[key] = current + delta
        elif current is not None and upsert:
            raise DuplicateKeyError("full: the upsert collides with the existing row")
        elif current is None and upsert:
            self.rows[key] = delta

    async def find_one(self, query: dict, projection: dict):
        key = (query["campaign_id"], query["day"])
        return {"count": self.rows[key]} if key in self.rows else None


class _NoIndexes:
    async def ensure(self) -> None:
        return None


async def test_the_mongo_counter_says_yes_until_the_day_is_full_then_no():
    fake = _FakeMongoCollection()
    counter = MongoDailyCounter({"campaign_daily_counts": fake}, _NoIndexes())  # type: ignore[arg-type]
    assert [await counter.take("c", "d", 2) for _ in range(3)] == [True, True, False]
    assert await counter.used("c", "d") == 2
    await counter.give_back("c", "d")
    assert await counter.take("c", "d", 2) is True
    await counter.give_back("c", "d")
    await counter.give_back("c", "d")
    await counter.give_back("c", "d")  # already zero: a no-op, never negative
    assert await counter.used("c", "d") == 0
