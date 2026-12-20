"""One contract suite for every store adapter: memory always, Mongo via mongomock when installed (or a real URL)."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters import memory as M
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.ports import UploadSession

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
RS = C.RecipientStatus


def _mongo_db():
    url = os.environ.get("CAMPAIGN_TEST_MONGO_URL")
    if url:
        from motor.motor_asyncio import AsyncIOMotorClient

        return AsyncIOMotorClient(url)["campaigns_contract_test"]
    extra = os.environ.get("CAMPAIGN_TEST_MONGOMOCK_PATH")
    if extra:
        sys.path.insert(0, extra)
    try:
        from mongomock_motor import AsyncMongoMockClient
    except ImportError:
        pytest.skip("mongomock_motor not installed and CAMPAIGN_TEST_MONGO_URL unset")
    return AsyncMongoMockClient()["t"]


@pytest.fixture(params=["memory", "mongo"])
async def stores(request):
    if request.param == "memory":
        return (
            M.MemoryCampaignStore(),
            M.MemoryRecipientStore(),
            M.MemoryAttemptStore(),
            M.MemoryUploadStore(),
            M.MemoryDncStore(),
        )
    from voiceai.modules.campaigns.adapters import mongo as G

    db = _mongo_db()
    for name in await db.list_collection_names():
        await db.drop_collection(name)
    G._ENSURED.discard(id(db))
    ix = G.MongoIndexes(db)
    return (
        G.MongoCampaignStore(db, ix),
        G.MongoRecipientStore(db, ix),
        G.MongoAttemptStore(db, ix),
        G.MongoUploadStore(db, ix),
        G.MongoDncStore(db, ix),
    )


def rec(i: int, campaign: str = "c1", shard: int = 0, phone: str | None = None) -> Recipient:
    return Recipient(recipient_id=f"r{i}", campaign_id=campaign, phone_e164=phone or f"+9190000{i:05d}", shard=shard)


async def test_campaign_store_roundtrip_cas_and_tenant_listing(stores):
    camps = stores[0]
    await camps.insert(Campaign(campaign_id="c1", tenant_id="t1", status=C.CampaignStatus.RUNNING))
    await camps.insert(Campaign(campaign_id="c2", tenant_id="t2"))
    assert (await camps.get("c1")).tenant_id == "t1" and await camps.get("nope") is None
    assert [c.campaign_id for c in await camps.list_for_tenant("t1")] == ["c1"]
    assert [c.campaign_id for c in await camps.list_running()] == ["c1"]
    assert await camps.cas_status("c1", C.CampaignStatus.RUNNING, C.CampaignStatus.PAUSED)
    assert not await camps.cas_status("c1", C.CampaignStatus.RUNNING, C.CampaignStatus.STOPPED), (
        "stale expectation loses"
    )
    assert (await camps.get("c1")).status == C.CampaignStatus.PAUSED and (await camps.get("c1")).version == 1
    await camps.add_event("c1", "u1", "running", "paused")


async def test_recipient_dedupe_claim_cas_and_listing(stores):
    recs = stores[1]
    assert await recs.add(rec(1), NOW) and await recs.add(rec(2), NOW) and await recs.add(rec(3, shard=1), NOW)
    assert not await recs.add(rec(9, phone=rec(1).phone_e164), NOW), "same phone in same campaign is a duplicate"
    assert await recs.add(rec(4, campaign="other", phone=rec(1).phone_e164), NOW), "other campaign may reuse the phone"

    until = NOW + timedelta(seconds=60)
    claimed = await recs.claim_batch("c1", frozenset({0}), 10, NOW, "tok", until)
    assert sorted(r.recipient_id for r in claimed) == ["r1", "r2"], "only shards I hold"
    assert all(r.status == RS.LEASED and r.lease_token == "tok" for r in claimed)
    assert await recs.claim_batch("c1", frozenset({0}), 10, NOW, "tok2", until) == [], "no double claim"
    assert await recs.claim_batch("c1", frozenset(), 10, NOW, "tok3", until) == []
    assert [r.recipient_id for r in await recs.claim_batch("c1", frozenset({1}), 1, NOW, "tok4", until)] == ["r3"]

    assert not await recs.cas("r1", expected=RS.LEASED, token="wrong", new=RS.DIALING)
    assert not await recs.cas("r1", expected=RS.PENDING, token="tok", new=RS.DIALING)
    assert await recs.cas("r1", expected=RS.LEASED, token="tok", new=RS.DIALING, attempt_count=1)
    got = await recs.get("r1")
    assert got.status == RS.DIALING and got.attempt_count == 1 and got.version == 2
    assert await recs.count_by_status("c1") == {RS.DIALING: 1, RS.LEASED: 2}

    assert [r.recipient_id for r in await recs.list_page("c1", None, None, 2)] == ["r1", "r2"]
    assert [r.recipient_id for r in await recs.list_page("c1", None, "r1", 5)] == ["r2", "r3"]
    assert [r.recipient_id for r in await recs.list_page("c1", RS.DIALING, None, 5)] == ["r1"]


async def test_claim_respects_queue_at_and_batch_limit(stores):
    recs = stores[1]
    for i in range(5):
        await recs.add(rec(i), NOW)
    later = Recipient(recipient_id="rx", campaign_id="c1", phone_e164="+919111111111", shard=0)
    await recs.add(later, NOW + timedelta(hours=1))
    got = await recs.claim_batch("c1", frozenset({0}), 3, NOW, "t", NOW + timedelta(seconds=60))
    assert len(got) == 3 and "rx" not in {r.recipient_id for r in got}


async def test_expired_lists_only_past_due_leases(stores):
    recs = stores[1]
    await recs.add(rec(1), NOW)
    await recs.add(rec(2), NOW)
    await recs.claim_batch("c1", frozenset({0}), 1, NOW, "a", NOW + timedelta(seconds=10))
    await recs.claim_batch("c1", frozenset({0}), 1, NOW, "b", NOW + timedelta(seconds=100))
    due = await recs.expired(RS.LEASED, NOW + timedelta(seconds=50), 10)
    assert [r.lease_token for r in due] == ["a"]
    assert await recs.expired(RS.DIALING, NOW + timedelta(days=1), 10) == []


async def test_attempt_store_unique_cas_and_open_listing(stores):
    atts = stores[2]
    a = Attempt(attempt_id="a1", recipient_id="r1", campaign_id="c1")
    await atts.insert(a)
    with pytest.raises(ValueError):
        await atts.insert(Attempt(attempt_id="a1", recipient_id="r2", campaign_id="c1"))
    assert [x.attempt_id for x in await atts.open_for_recipient("r1")] == ["a1"]
    assert await atts.cas_state("a1", expected=C.AttemptState.RESERVED, new=C.AttemptState.ACCEPTED, call_id="k")
    assert not await atts.cas_state("a1", expected=C.AttemptState.RESERVED, new=C.AttemptState.UNKNOWN)
    assert await atts.open_for_recipient("r1") == []


async def test_attempt_get_billing_cas_and_reconciler_work_lists(stores):
    atts = stores[2]
    old, new = NOW - timedelta(hours=2), NOW - timedelta(minutes=1)
    await atts.insert(Attempt(attempt_id="a1", recipient_id="r1", campaign_id="c1", started_at=old, partner_id="p"))
    await atts.insert(Attempt(attempt_id="a2", recipient_id="r2", campaign_id="c1", started_at=new, partner_id="p"))
    assert (await atts.get("a1")).partner_id == "p" and await atts.get("zz") is None
    for aid in ("a1", "a2"):
        await atts.cas_state(aid, expected=C.AttemptState.RESERVED, new=C.AttemptState.ACCEPTED)
    assert [a.attempt_id for a in await atts.stale(C.AttemptState.ACCEPTED, NOW - timedelta(hours=1), 10)] == ["a1"]
    assert await atts.stale(C.AttemptState.UNKNOWN, NOW, 10) == []
    assert await atts.cas_state(
        "a1",
        expected=C.AttemptState.ACCEPTED,
        new=C.AttemptState.ANSWERED,
        billing_state=C.BillingState.PENDING,
        talk_seconds=33,
        outcome_at=old,
    )
    assert [a.attempt_id for a in await atts.billing_due(NOW, 10)] == ["a1"]
    assert await atts.billing_due(old - timedelta(hours=1), 10) == []
    assert await atts.cas_billing("a1", expected=C.BillingState.PENDING, new=C.BillingState.CHARGED, charge_txn_id="t1")
    assert not await atts.cas_billing("a1", expected=C.BillingState.PENDING, new=C.BillingState.FAILED)
    done = await atts.get("a1")
    assert done.billing_state == C.BillingState.CHARGED and done.charge_txn_id == "t1" and done.talk_seconds == 33
    assert await atts.billing_due(NOW, 10) == []


async def test_upload_store_roundtrips_bytes_and_error_tuples(stores):
    ups = stores[3]
    s = UploadSession(
        upload_id="u1",
        campaign_id="c1",
        offset=5,
        tail=b"\xc3",
        carry="a,b",
        header=["phone"],
        line=2,
        errors=[(3, "invalid phone")],
    )
    await ups.create(s)
    got = await ups.get("u1")
    assert got == s and await ups.get("zzz") is None
    got.offset = 9
    await ups.save(got)
    assert (await ups.get("u1")).offset == 9


async def test_counters_track_every_transition_and_match_ground_truth(stores):
    recs = stores[1]
    for i in range(6):
        await recs.add(rec(i, shard=i % 2), NOW)
    assert await recs.count_by_status("c1") == {RS.PENDING: 6}
    await recs.claim_batch("c1", frozenset({0, 1}), 4, NOW, "t", NOW + timedelta(seconds=60))
    assert await recs.cas("r0", expected=RS.LEASED, token="t", new=RS.DIALING)
    assert await recs.cas("r0", expected=RS.DIALING, token="t", new=RS.AWAITING_OUTCOME)
    assert not await recs.cas("r0", expected=RS.DIALING, token="t", new=RS.FAILED), "failed CAS must not count"
    fast = await recs.count_by_status("c1")
    assert fast == await recs.exact_counts("c1") == {RS.PENDING: 2, RS.LEASED: 3, RS.AWAITING_OUTCOME: 1}
    assert await recs.recount("c1") == {}


async def test_duplicate_add_does_not_count_and_campaigns_are_separate(stores):
    recs = stores[1]
    await recs.add(rec(1), NOW)
    assert not await recs.add(rec(2, phone=rec(1).phone_e164), NOW)
    await recs.add(rec(3, campaign="c2", phone="+919222222222"), NOW)
    assert await recs.count_by_status("c1") == {RS.PENDING: 1}
    assert await recs.count_by_status("c2") == {RS.PENDING: 1}
    assert await recs.count_by_status("none") == {}


async def test_recount_detects_and_repairs_injected_drift(stores):
    recs = stores[1]
    for i in range(4):
        await recs.add(rec(i), NOW)
    if hasattr(recs, "_counts"):  # memory
        recs._counts[("c1", 0)][RS.PENDING] += 5
    else:  # mongo: corrupt one counter document
        await recs._counters.update_one({"_id": "c1:0"}, {"$inc": {"counts.pending": 5}})
    assert await recs.count_by_status("c1") == {RS.PENDING: 9}
    assert await recs.recount("c1") == {RS.PENDING: 5}
    assert await recs.count_by_status("c1") == {RS.PENDING: 4}
    assert await recs.recount("c1") == {}


async def test_dnc_store_is_tenant_scoped_idempotent_and_paged(stores):
    dnc = stores[4]
    assert await dnc.add("t1", ["+919000000001", "+919000000002"], "manual", "u1") == 2
    assert await dnc.add("t1", ["+919000000002", "+919000000003"], "manual", "u1") == 1
    assert await dnc.contains("t1", "+919000000001") and not await dnc.contains("t2", "+919000000001")
    assert await dnc.list_page("t2", None, 10) == []
    assert await dnc.list_page("t1", None, 2) == ["+919000000001", "+919000000002"]
    assert await dnc.list_page("t1", "+919000000002", 2) == ["+919000000003"]
    assert await dnc.remove("t1", ["+919000000001", "+919999999999"]) == 1
    assert not await dnc.contains("t1", "+919000000001")


async def test_in_flight_counts_hold_only_reserved_and_accepted(stores):
    atts = stores[2]
    for i, (camp, did) in enumerate([("c1", "d1"), ("c1", "d2"), ("c2", "d1")]):
        await atts.insert(
            Attempt(attempt_id=f"f{i}", recipient_id=f"r{i}", campaign_id=camp, partner_id="p", from_did=did)
        )
    assert await atts.count_in_flight(campaign_id="c1") == 2 and await atts.count_in_flight(partner_id="p") == 3
    assert await atts.count_in_flight(from_did="d1") == 2
    await atts.cas_state("f0", expected=C.AttemptState.RESERVED, new=C.AttemptState.ACCEPTED)
    assert await atts.count_in_flight(campaign_id="c1") == 2, "accepted still holds a slot"
    await atts.cas_state("f0", expected=C.AttemptState.ACCEPTED, new=C.AttemptState.ANSWERED)
    await atts.cas_state("f1", expected=C.AttemptState.RESERVED, new=C.AttemptState.UNKNOWN)
    assert await atts.count_in_flight(campaign_id="c1") == 0 and await atts.count_in_flight(from_did="d1") == 1


async def test_attempt_summary_and_recipient_history_contract(stores):
    atts = stores[2]
    t0 = NOW
    for i, (state, disp, talk) in enumerate(
        [
            (C.AttemptState.ANSWERED, "answered", 30),
            (C.AttemptState.MISSED, "no_answer", 0),
            (C.AttemptState.ACCEPTED, None, 0),
        ]
    ):
        await atts.insert(
            Attempt(
                attempt_id=f"s{i}",
                recipient_id="rx" if i < 2 else "ry",
                campaign_id="c1",
                started_at=t0 + timedelta(minutes=i),
            )
        )
        await atts.cas_state(f"s{i}", expected=C.AttemptState.RESERVED, new=C.AttemptState.ACCEPTED)
        if state != C.AttemptState.ACCEPTED:
            await atts.cas_state(
                f"s{i}", expected=C.AttemptState.ACCEPTED, new=state, disposition=disp, talk_seconds=talk
            )
    await atts.insert(Attempt(attempt_id="other", recipient_id="rz", campaign_id="c2"))
    s = await atts.summary("c1")
    assert s.total == 3 and s.talk_seconds == 30
    assert s.by_state == {"answered": 1, "missed": 1, "accepted": 1}
    assert s.by_disposition == {"answered": 1, "no_answer": 1, "in_flight": 1}
    assert [a.attempt_id for a in await atts.list_for_recipient("rx")] == ["s0", "s1"]
    assert (await atts.summary("nope")).total == 0
