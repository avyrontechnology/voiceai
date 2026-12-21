"""Importing saved lead lists into a campaign (spec 0091): same per-row rules as a CSV upload."""

from __future__ import annotations

from typing import Any

from dependency_injector import providers
from httpx import ASGITransport, AsyncClient

from voiceai.core.app_factory import create_app
from voiceai.core.container import build_container
from voiceai.core.environment import Environment
from voiceai.modules import campaigns as campaigns_module
from voiceai.modules.auth import Principal
from voiceai.modules.campaigns.tests.test_controller import BODY, P, StaticPartners, _Auth, _service, make

ENTRIES: list[dict[str, Any]] = [
    {"to_number": "9876543210", "variables": {"name": "Asha", "city": "Pune"}},
    {"to_number": "not-a-phone", "variables": {}},
    {
        "to_number": "+14155550123",
        "variables": {"name": "Bob", "consent_source": "web-form", "consent_at": "2026-01-02T03:04:05"},
    },
    {"to_number": "+14155550199", "variables": {"timezone": "Mars/Base"}},
]


class _FakeLeadLists:
    """Stands in for the request-tenant-bound lead_lists service."""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self.asked: list[list[str]] = []
        self.service: Any = None

    async def materialize_entries(self, lead_list_ids: list[str]) -> list[dict[str, Any]]:
        self.asked.append(lead_list_ids)
        return [dict(e, variables=dict(e["variables"])) for e in self.entries]


def _client(role: str | None = "owner", flag: str = "acme", tenant: str = "acme") -> tuple[AsyncClient, _FakeLeadLists]:
    env = Environment(campaigns_v2_tenants=flag)
    container = build_container(env)
    principal = Principal(user_id="u1", email="u@x.io", org_id=tenant, tenant_id=tenant, role=role)
    fake = _FakeLeadLists(ENTRIES)
    container.auth_service.override(providers.Object(_Auth(principal)))
    service = _service(env, StaticPartners())
    container.campaigns_service.override(providers.Object(service))
    fake.service = service
    container.lead_lists_service.override(providers.Object(fake))
    app = create_app(env=env, container=container, modules=[campaigns_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://campaigns.test"), fake


def _url(cid: str) -> str:
    return f"{P}/{cid}/recipients/lead-lists"


async def test_import_counts_valid_invalid_and_bad_compliance_rows():
    c, fake = _client()
    cid = await make(c)
    r = await c.post(_url(cid), json={"lead_list_ids": ["l1", "l2"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["accepted"], data["duplicates"], data["invalid"]) == (2, 0, 2)
    assert data["errors"][0] == [2, "invalid phone"] and data["errors"][1][0] == 4
    assert fake.asked == [["l1", "l2"]]
    rows = await fake.service._repo.recipients.list_page(cid, None, None, 100)
    assert sorted(x.phone_e164 for x in rows) == ["+14155550123", "+919876543210"]
    asha = next(x for x in rows if x.phone_e164 == "+919876543210")
    assert asha.variables == {"name": "Asha", "city": "Pune"}


async def test_importing_the_same_lists_twice_is_all_duplicates():
    c, _ = _client()
    cid = await make(c)
    await c.post(_url(cid), json={"lead_list_ids": ["l1"]})
    again = (await c.post(_url(cid), json={"lead_list_ids": ["l1"]})).json()["data"]
    assert (again["accepted"], again["duplicates"]) == (0, 2)


async def test_lead_consent_beats_the_request_pair_and_the_pair_fills_the_rest():
    c, fake = _client()
    cid = await make(c)
    body = {"lead_list_ids": ["l1"], "consent_source": "csv-import", "consent_at": "2026-05-06T07:08:09+00:00"}
    assert (await c.post(_url(cid), json=body)).status_code == 200
    rows = {x.phone_e164: x for x in await fake.service._repo.recipients.list_page(cid, None, None, 100)}
    assert rows["+14155550123"].consent_source == "web-form"
    assert rows["+919876543210"].consent_source == "csv-import"
    assert "consent_source" not in rows["+14155550123"].variables


async def test_consent_must_be_a_pair_and_lists_are_required():
    c, _ = _client()
    cid = await make(c)
    assert (await c.post(_url(cid), json={"lead_list_ids": ["l1"], "consent_source": "x"})).status_code == 422
    assert (await c.post(_url(cid), json={"lead_list_ids": []})).status_code == 422


async def test_foreign_campaign_flag_off_and_read_only_roles_are_refused():
    owner, _ = _client()
    cid = await make(owner)
    other, _ = _client(tenant="beta", flag="acme,beta")
    assert (await other.post(_url(cid), json={"lead_list_ids": ["l1"]})).status_code == 404
    off, _ = _client(flag="")
    assert (await off.post(_url("x"), json={"lead_list_ids": ["l1"]})).status_code == 404
    viewer, _ = _client(role="viewer")
    assert (await viewer.post(_url("x"), json={"lead_list_ids": ["l1"]})).status_code == 403
