"""Add, edit and remove leads inside a list (spec 0095)."""

from __future__ import annotations

from httpx import AsyncClient

from voiceai.modules.lead_lists.tests.test_controller import CSV_TEXT, PREFIX, _client


async def _list(c: AsyncClient) -> tuple[str, str]:
    r = await c.post(
        f"{PREFIX}/lead-lists/csv",
        data={"name": "L", "field_mapping": '{"Mobile": "phone", "Full Name": "name"}', "duplicate_option": "skip"},
        files={"file": ("leads.csv", CSV_TEXT, "text/csv")},
    )
    list_id = r.json()["data"]["list_id"]
    leads = (await c.get(f"{PREFIX}/lead-lists/{list_id}/leads")).json()["data"]
    return list_id, leads[0]["lead_id"]


async def _count(c: AsyncClient, list_id: str) -> int:
    return int((await c.get(f"{PREFIX}/lead-lists/{list_id}")).json()["data"]["lead_count"])


async def test_add_lead_with_new_fields_and_count() -> None:
    c = await _client()
    list_id, _ = await _list(c)
    r = await c.post(
        f"{PREFIX}/lead-lists/{list_id}/leads",
        json={"phone": " +91 98765 43210 ", "name": "Ravi", "custom_fields": {"city": "Pune", "blank": " "}},
    )
    assert r.status_code == 201, r.text
    lead = r.json()["data"]
    assert lead["phone"] == "+91 98765 43210" and lead["custom_fields"] == {"city": "Pune"}
    assert await _count(c, list_id) == 2
    dup = await c.post(f"{PREFIX}/lead-lists/{list_id}/leads", json={"phone": "+91 98765 43210"})
    assert dup.status_code == 409 and await _count(c, list_id) == 2
    assert (await c.post(f"{PREFIX}/lead-lists/{list_id}/leads", json={"phone": "123"})).status_code == 400


async def test_edit_replaces_fields_and_changes_only_sent_keys() -> None:
    c = await _client()
    list_id, lead_id = await _list(c)
    url = f"{PREFIX}/lead-lists/{list_id}/leads/{lead_id}"
    r = await c.patch(url, json={"custom_fields": {"city": "Delhi", "plan": "Premium"}})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["custom_fields"] == {"city": "Delhi", "plan": "Premium"}
    assert data["name"] == "Asha" and data["phone"] == "+911111111111", "unsent keys are untouched"
    r = await c.patch(url, json={"name": "Asha K", "custom_fields": {"plan": "Premium"}})
    assert r.json()["data"]["custom_fields"] == {"plan": "Premium"}, "leaving a field out removes it"
    assert r.json()["data"]["name"] == "Asha K"
    assert (await c.patch(url, json={"name": None})).json()["data"]["name"] is None
    assert (await c.patch(url, json={"phone": "+911111111111"})).status_code == 200, "own phone is not a duplicate"


async def test_edit_phone_collision_and_validation() -> None:
    c = await _client()
    list_id, lead_id = await _list(c)
    other = (await c.post(f"{PREFIX}/lead-lists/{list_id}/leads", json={"phone": "+912222222222"})).json()["data"]
    url = f"{PREFIX}/lead-lists/{list_id}/leads/{other['lead_id']}"
    assert (await c.patch(url, json={"phone": "+911111111111"})).status_code == 409
    assert (await c.patch(url, json={"phone": "12"})).status_code == 400
    assert (await c.patch(url, json={"custom_fields": {"": "x"}})).status_code == 400
    assert (await c.patch(url, json={"custom_fields": {"k": "v" * 501}})).status_code == 400
    assert (await c.patch(url, json={"surprise": 1})).status_code == 422
    assert lead_id != other["lead_id"]


async def test_delete_lead_and_wrong_list() -> None:
    c = await _client()
    list_id, lead_id = await _list(c)
    other_list, _ = await _list(c)
    assert (await c.delete(f"{PREFIX}/lead-lists/{other_list}/leads/{lead_id}")).status_code == 404
    assert (await c.patch(f"{PREFIX}/lead-lists/{other_list}/leads/{lead_id}", json={"name": "x"})).status_code == 404
    assert (await c.delete(f"{PREFIX}/lead-lists/{list_id}/leads/{lead_id}")).status_code == 200
    assert await _count(c, list_id) == 0
    assert (await c.get(f"{PREFIX}/lead-lists/{list_id}/leads")).json()["data"] == []
    assert (await c.delete(f"{PREFIX}/lead-lists/{list_id}/leads/{lead_id}")).status_code == 404


async def test_viewer_cannot_write_leads() -> None:
    c = await _client("viewer")
    assert (await c.post(f"{PREFIX}/lead-lists/x/leads", json={"phone": "+911111111111"})).status_code == 403
