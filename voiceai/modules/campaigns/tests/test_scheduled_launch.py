"""Scheduled launch (spec 0105): set a start time, schedule, the worker starts it on time, cancel, no funds."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.tests.test_controller import BODY, P
from voiceai.modules.campaigns.tests.test_lead_import import _client
from voiceai.modules.campaigns.tests.world import World
from voiceai.modules.campaigns.worker.loop import WorkerLoop

pytestmark = pytest.mark.asyncio

FUTURE = "2099-01-01T09:00:00+05:30"
PAST = "2020-01-01T09:00:00+05:30"


async def _campaign_with_recipient(c, fake, when: str | None = FUTURE) -> str:
    from voiceai.modules.campaigns.utils import new_recipient

    body = {**BODY, **({"scheduled_at": when} if when else {})}
    made = await c.post(P, json=body)
    assert made.status_code == 201, made.text
    cid = made.json()["data"]["campaign_id"]
    camp = await fake.service._repo.campaigns.get(cid)
    row = new_recipient(camp, "+919876543210", {}, fake.service._ids, {})
    await fake.service._repo.recipients.add(row, fake.service._clock.now())
    return cid


async def test_the_start_time_needs_a_zone_and_is_returned():
    c, _ = _client()
    assert (await c.post(P, json={**BODY, "scheduled_at": "2099-01-01T09:00:00"})).status_code == 422
    ok = await c.post(P, json={**BODY, "scheduled_at": FUTURE})
    assert ok.json()["data"]["scheduled_at"].startswith("2099-01-01T09:00:00")
    assert (await c.post(P, json=BODY)).json()["data"]["scheduled_at"] is None


async def test_schedule_needs_a_future_start_time_and_recipients_and_unschedule_returns_to_draft():
    c, fake = _client()
    no_time = await c.post(P, json=BODY)
    cid0 = no_time.json()["data"]["campaign_id"]
    assert (await c.post(f"{P}/{cid0}/schedule")).status_code in (400, 422)  # no recipients, no time
    past = await _campaign_with_recipient(c, fake, PAST)
    assert (await c.post(f"{P}/{past}/schedule")).status_code in (400, 422)
    untimed = await _campaign_with_recipient(c, fake, None)
    assert (await c.post(f"{P}/{untimed}/schedule")).status_code in (400, 422)
    cid = await _campaign_with_recipient(c, fake)
    done = await c.post(f"{P}/{cid}/schedule")
    assert done.status_code == 200 and done.json()["data"]["status"] == "scheduled"
    assert (await c.post(f"{P}/{cid}/schedule")).status_code == 409  # already scheduled
    back = await c.post(f"{P}/{cid}/unschedule")
    assert back.json()["data"]["status"] == "draft"
    assert (await c.post(f"{P}/{cid}/unschedule")).status_code == 409  # a draft has nothing to cancel


async def test_a_scheduled_campaign_can_still_start_now_or_be_stopped():
    c, fake = _client()
    a = await _campaign_with_recipient(c, fake)
    await c.post(f"{P}/{a}/schedule")
    assert (await c.post(f"{P}/{a}/start")).json()["data"]["status"] == "running"
    b = await _campaign_with_recipient(c, fake)
    await c.post(f"{P}/{b}/schedule")
    assert (await c.post(f"{P}/{b}/stop")).json()["data"]["status"] == "stopped"


def _scheduled_world(at: datetime) -> World:
    w = World(recipients=2, status=C.CampaignStatus.SCHEDULED)
    w.campaigns.rows["c1"].scheduled_at = at
    return w


def _loop(w: World) -> WorkerLoop:
    return WorkerLoop("w1", w.campaigns, w.recipients, w.dialer(), w.leases, w.clock, w.ids, 50)


async def test_the_worker_starts_it_only_once_the_time_has_come_and_then_dials():
    w = _scheduled_world(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))
    await w.seed()
    w.clock.now = lambda: datetime(2026, 1, 1, 11, 59, tzinfo=timezone.utc)  # type: ignore[method-assign]
    loop = _loop(w)
    await loop.tick()
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.SCHEDULED and not w.trunk.calls
    w.clock.now = lambda: datetime(2026, 1, 1, 12, 0, 1, tzinfo=timezone.utc)  # type: ignore[method-assign]
    await loop.tick()
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.RUNNING
    await loop.tick()
    assert w.trunk.calls, "dials after it started"
    assert w.campaigns.events[-1][2:] == ("scheduled", C.SCHEDULED_START_EVENT)


async def test_two_workers_starting_the_same_campaign_record_one_start():
    w = _scheduled_world(datetime(2020, 1, 1, tzinfo=timezone.utc))
    await w.seed()
    a, b = _loop(w), _loop(w)
    await a._start_due_scheduled()
    await b._start_due_scheduled()
    assert [e for e in w.campaigns.events if e[0] == "c1"].__len__() == 1


async def test_a_campaign_with_too_little_balance_pauses_with_a_reason_instead_of_running():
    w = _scheduled_world(datetime(2020, 1, 1, tzinfo=timezone.utc))
    await w.seed()
    loop = _loop(w)

    async def broke(_campaign: object) -> bool:
        return False

    loop.dialer.billing.can_afford = broke  # type: ignore[method-assign]
    await loop.tick()
    assert w.campaigns.rows["c1"].status == C.CampaignStatus.PAUSED
    assert w.campaigns.events[-1][2:] == ("scheduled", C.SCHEDULED_NO_FUNDS_EVENT)
    assert not w.trunk.calls


async def test_a_draft_or_stopped_campaign_with_a_start_time_never_starts_by_itself():
    for status in (C.CampaignStatus.DRAFT, C.CampaignStatus.STOPPED, C.CampaignStatus.PAUSED):
        w = World(recipients=1, status=status)
        w.campaigns.rows["c1"].scheduled_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        await w.seed()
        await _loop(w).tick()
        assert w.campaigns.rows["c1"].status == status and not w.trunk.calls


async def test_the_retry_copy_does_not_inherit_a_start_time():
    from voiceai.modules.campaigns.tests.test_retry_delete import _seed

    c, fake = _client()
    cid = (await c.post(P, json={**BODY, "scheduled_at": FUTURE})).json()["data"]["campaign_id"]
    await _seed(fake.service, cid)
    new = (await c.post(f"{P}/{cid}/retry-failed")).json()["data"]
    assert new["scheduled_at"] is None and new["status"] == "draft"
