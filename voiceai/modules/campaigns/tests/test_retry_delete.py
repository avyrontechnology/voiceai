"""Campaign retry-failed and delete (spec 0093)."""

from __future__ import annotations

from typing import Any

from voiceai.modules.campaigns.constants import CampaignStatus as CS
from voiceai.modules.campaigns.constants import RecipientStatus as RS
from voiceai.modules.campaigns.tests.test_lead_import import _client
from voiceai.modules.campaigns.tests.test_controller import P, make

CSV_ROWS = {
    "+919876543210": RS.FAILED,
    "+919876543211": RS.EXHAUSTED,
    "+919876543212": RS.ANSWERED,
    "+919876543213": RS.DNC,
}


async def _seed(service: Any, cid: str, status: CS = CS.COMPLETED) -> None:
    from voiceai.modules.campaigns.utils import new_recipient

    camp = await service._repo.campaigns.get(cid)
    for phone, rstatus in CSV_ROWS.items():
        row = new_recipient(
            camp,
            phone,
            {"name": phone[-2:]},
            service._ids,
            {"consent_source": "web", "consent_at": "2026-01-02T03:04:05+00:00"},
        )
        await service._repo.recipients.add(row, service._clock.now())
        if rstatus != RS.PENDING:
            await service._repo.recipients.cas(row.recipient_id, expected=RS.PENDING, token=None, new=rstatus)
    await service._repo.campaigns.cas_status(cid, CS.DRAFT, status)


async def test_retry_copies_only_failed_and_exhausted_into_a_new_draft() -> None:
    c, fake = _client()
    cid = await make(c)
    await _seed(fake.service, cid)
    r = await c.post(f"{P}/{cid}/retry-failed")
    assert r.status_code == 201, r.text
    new = r.json()["data"]
    assert new["campaign_id"] != cid and new["name"] == "Diwali (retry)" and new["status"] == "draft"
    rows = await fake.service._repo.recipients.list_page(new["campaign_id"], None, None, 100)
    assert sorted(x.phone_e164 for x in rows) == ["+919876543210", "+919876543211"]
    assert all(x.status == RS.PENDING and x.consent_source == "web" for x in rows)
    assert rows[0].variables  # variables travel with the row
    old = (await c.get(f"{P}/{cid}")).json()["data"]
    assert old["status"] == "completed" and old["counts"]["failed"] == 1, "source is untouched"


async def test_retry_refused_while_live_or_with_nothing_to_retry() -> None:
    c, fake = _client()
    live = await make(c)
    await _seed(fake.service, live, CS.RUNNING)
    assert (await c.post(f"{P}/{live}/retry-failed")).status_code == 409
    empty = await make(c)
    await fake.service._repo.campaigns.cas_status(empty, CS.DRAFT, CS.STOPPED)
    assert (await c.post(f"{P}/{empty}/retry-failed")).status_code == 400


async def test_delete_only_draft_completed_stopped_and_hides_it() -> None:
    c, fake = _client()
    live = await make(c)
    await fake.service._repo.campaigns.cas_status(live, CS.DRAFT, CS.RUNNING)
    assert (await c.delete(f"{P}/{live}")).status_code == 409
    done = await make(c)
    await _seed(fake.service, done)
    assert (await c.delete(f"{P}/{done}")).status_code == 200
    assert (await c.get(f"{P}/{done}")).status_code == 404
    ids = [x["campaign_id"] for x in (await c.get(P)).json()["data"]]
    assert done not in ids and live in ids
    assert len(await fake.service._repo.recipients.list_page(done, None, None, 100)) == 4, "history is kept"
    assert (await c.delete(f"{P}/{done}")).status_code == 404


async def test_read_only_roles_cannot_retry_or_delete() -> None:
    c, fake = _client(role="viewer")
    assert (await c.delete(f"{P}/x")).status_code in (401, 403, 404)
    assert (await c.post(f"{P}/x/retry-failed")).status_code in (401, 403, 404)


async def test_archive_and_restore_flip_only_the_flag() -> None:
    c, fake = _client()
    cid = await make(c)
    await _seed(fake.service, cid)
    arch = (await c.post(f"{P}/{cid}/archive")).json()["data"]
    assert arch["archived"] is True and arch["status"] == "completed" and arch["counts"]["failed"] == 1
    assert (await c.post(f"{P}/{cid}/archive")).status_code == 200, "repeat is idempotent"
    listed = {x["campaign_id"]: x for x in (await c.get(P)).json()["data"]}
    assert listed[cid]["archived"] is True
    assert (await c.post(f"{P}/{cid}/unarchive")).json()["data"]["archived"] is False
    events = [e for e in fake.service._repo.campaigns.events if e[0] == cid]
    assert [e[3] for e in events if e[3] in ("archived", "restored")] == ["archived", "restored"]


async def test_live_campaign_cannot_be_archived_and_foreign_id_is_404() -> None:
    c, fake = _client()
    cid = await make(c)
    await fake.service._repo.campaigns.cas_status(cid, CS.DRAFT, CS.RUNNING)
    assert (await c.post(f"{P}/{cid}/archive")).status_code == 409
    assert (await c.post(f"{P}/nope/archive")).status_code == 404


async def test_retry_copy_keeps_the_daily_limit_and_its_zone() -> None:
    c, fake = _client()
    made = await c.post(
        P, json={"name": "Diwali", "agent_id": "agent-1", "daily_call_cap": 120, "cap_timezone": "Asia/Dubai"}
    )
    cid = made.json()["data"]["campaign_id"]
    await _seed(fake.service, cid)
    new = (await c.post(f"{P}/{cid}/retry-failed")).json()["data"]
    assert (new["daily_call_cap"], new["cap_timezone"]) == (120, "Asia/Dubai")
