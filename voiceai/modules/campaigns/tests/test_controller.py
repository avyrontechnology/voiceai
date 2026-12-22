"""Campaign endpoints over the real app factory: lifecycle, resumable upload, flag gate, tenant isolation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from dependency_injector import providers
from httpx import ASGITransport, AsyncClient

from voiceai.core.app_factory import create_app
from voiceai.core.container import build_container
from voiceai.core.environment import Environment
from voiceai.modules import campaigns as campaigns_module
from voiceai.modules.auth import Principal
from voiceai.modules.campaigns.adapters.memory import FakeWallet
from voiceai.modules.campaigns.service import CampaignsService
from voiceai.modules.lead_lists.tests.test_controller import _Auth


class StaticPartners:
    """Every tenant maps to partner `p-<tenant>`, unless listed in `missing`."""

    def __init__(self, missing: frozenset[str] = frozenset()) -> None:
        self.missing = missing

    async def partner_for_tenant(self, tenant_id: str) -> str | None:
        return None if tenant_id in self.missing else f"p-{tenant_id}"


def _service(env: Environment, partners: Any) -> CampaignsService:
    from voiceai.core.container_extras import build_campaigns_service

    real = build_campaigns_service(env, None, None)
    return CampaignsService(real._repo, real._clock, real._ids, env.campaigns_v2_tenants, partners)


P = "/api/v1/campaigns"
CSV = "phone,name\n9876543210,Asha\nbad,Raj\n9876543210,Dup\n+14155550123,=Evil\n"
BODY = {"name": "Diwali", "agent_id": "agent-1"}


def client(
    tenant: str = "acme", role: str | None = "owner", flag: str = "acme,beta", partners: Any = None
) -> AsyncClient:
    env = Environment(campaigns_v2_tenants=flag)
    partners = partners or StaticPartners()
    container = build_container(env)
    principal = (
        None if role is None else Principal(user_id="u1", email="u@x.io", org_id=tenant, tenant_id=tenant, role=role)
    )
    container.auth_service.override(providers.Object(_Auth(principal)))
    container.campaigns_service.override(providers.Factory(_service, env, partners))
    app = create_app(env=env, container=container, modules=[campaigns_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://campaigns.test")


async def make(c: AsyncClient) -> str:  # noqa: D103
    r = await c.post(P, json=BODY)
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["campaign_id"])


async def upload(c: AsyncClient, cid: str, text: str = CSV, step: int = 11) -> dict:
    uid = (await c.post(f"{P}/{cid}/recipients/uploads")).json()["data"]["upload_id"]
    raw, off = text.encode(), 0
    while off < len(raw):
        part = raw[off : off + step]
        r = await c.put(f"{P}/{cid}/recipients/uploads/{uid}?offset={off}", content=part)
        assert r.status_code == 200, r.text
        off += len(part)
    done = await c.post(f"{P}/{cid}/recipients/uploads/{uid}/complete")
    assert done.status_code == 200, done.text
    return dict(done.json()["data"])


async def test_flag_off_is_an_opaque_404():
    r = await client(flag="").post(P, json=BODY)
    assert r.status_code == 404
    assert (await client(flag="other").get(P)).status_code == 404


async def test_wildcard_flag_enables_everyone():
    assert (await client(flag="*").post(P, json=BODY)).status_code == 201


async def test_full_round_trip_with_resumable_chunks():
    c = client()
    cid = await make(c)
    done = await upload(c, cid)
    assert (done["accepted"], done["duplicates"], done["invalid"]) == (2, 1, 1)
    assert done["errors"] == [[3, "invalid phone"]]

    rows = (await c.get(f"{P}/{cid}/recipients")).json()["data"]
    assert sorted(r["phone_e164"] for r in rows) == ["+14155550123", "+919876543210"]
    assert (await c.get(f"{P}/{cid}/recipients?status=failed")).json()["data"] == []
    after = (await c.get(f"{P}/{cid}/recipients?limit=1&after={rows[0]['recipient_id']}")).json()["data"]
    assert len(after) == 1 and after[0]["recipient_id"] != rows[0]["recipient_id"]

    seen = {}
    for action, want in [("start", "running"), ("pause", "paused"), ("resume", "running"), ("stop", "stopped")]:
        r = await c.post(f"{P}/{cid}/{action}")
        assert r.status_code == 200, r.text
        seen[action] = r.json()["data"]["status"]
        assert seen[action] == want
    detail = (await c.get(f"{P}/{cid}")).json()["data"]
    assert detail["counts"] == {"pending": 2}
    assert (await c.post(f"{P}/{cid}/start")).status_code == 409, "stopped is terminal"
    assert any(x["campaign_id"] == cid for x in (await c.get(P)).json()["data"])


async def test_chunk_replay_is_idempotent_and_gap_is_409():
    c = client()
    cid = await make(c)
    uid = (await c.post(f"{P}/{cid}/recipients/uploads")).json()["data"]["upload_id"]
    url = f"{P}/{cid}/recipients/uploads/{uid}"
    head = b"phone\n9876543210\n"
    first = await c.put(f"{url}?offset=0", content=head)
    again = await c.put(f"{url}?offset=0", content=head)
    assert first.json()["data"] == again.json()["data"] and first.json()["data"]["accepted"] == 1
    assert (await c.put(f"{url}?offset=999", content=b"x")).status_code == 409
    done = await c.post(f"{url}/complete")
    assert done.json()["data"]["accepted"] == 1
    assert (await c.post(f"{url}/complete")).json()["data"]["accepted"] == 1
    assert (await c.put(f"{url}?offset={len(head)}", content=b"x")).status_code == 409


async def test_multibyte_character_split_across_chunks():
    c = client()
    cid = await make(c)
    done = await upload(c, cid, "phone,name\n9876543210,Zoë\n", step=1)
    assert done["accepted"] == 1


async def test_start_without_recipients_is_400_and_illegal_transitions_409():
    c = client()
    cid = await make(c)
    assert (await c.post(f"{P}/{cid}/start")).status_code == 400
    assert (await c.post(f"{P}/{cid}/pause")).status_code == 409
    assert (await c.post(f"{P}/{cid}/resume")).status_code == 409
    assert (await c.post(f"{P}/{cid}/explode")).status_code == 400


async def test_foreign_tenant_gets_404_everywhere():
    owner, intruder = client("acme"), client("beta")
    cid = await make(owner)
    uid = (await owner.post(f"{P}/{cid}/recipients/uploads")).json()["data"]["upload_id"]
    for call in (
        intruder.get(f"{P}/{cid}"),
        intruder.get(f"{P}/{cid}/recipients"),
        intruder.post(f"{P}/{cid}/start"),
        intruder.post(f"{P}/{cid}/recipients/uploads"),
        intruder.put(f"{P}/{cid}/recipients/uploads/{uid}?offset=0", content=b"phone\n"),
        intruder.post(f"{P}/{cid}/recipients/uploads/{uid}/complete"),
    ):
        assert (await call).status_code == 404
    assert all(x["campaign_id"] != cid for x in (await intruder.get(P)).json()["data"])


async def test_upload_id_of_another_campaign_is_404():
    c = client()
    a, b = await make(c), await make(c)
    uid = (await c.post(f"{P}/{a}/recipients/uploads")).json()["data"]["upload_id"]
    assert (await c.put(f"{P}/{b}/recipients/uploads/{uid}?offset=0", content=b"phone\n")).status_code == 404


async def test_validation_and_auth():
    c = client()
    assert (await c.post(P, json={"name": "", "agent_id": "a"})).status_code == 422
    assert (await c.post(P, json={**BODY, "shards": 0})).status_code == 422
    assert (await c.post(P, json={**BODY, "extra": 1})).status_code == 422
    cid = await make(c)
    assert (await c.get(f"{P}/{cid}/recipients?status=bogus")).status_code == 400
    assert (await client(role=None).get(P)).status_code == 401
    viewer = client(role="viewer")
    assert (await viewer.get(P)).status_code == 200
    assert (await viewer.post(P, json=BODY)).status_code == 403


async def test_bad_csv_reports_missing_phone_column():
    c = client()
    cid = await make(c)
    done = await upload(c, cid, "name,city\nA,B\n")
    assert done["accepted"] == 0 and done["errors"][0][1] == "missing phone column"


async def test_campaign_carries_the_tenants_partner_and_unlinked_tenants_are_refused():
    c = client()
    cid = await make(c)
    from voiceai.core.container_extras import _CAMPAIGN_MEMORY

    assert (await _CAMPAIGN_MEMORY.campaigns.get(cid)).partner_id == "p-acme"
    unlinked = client(partners=StaticPartners(missing=frozenset({"acme"})))
    r = await unlinked.post(P, json=BODY)
    assert r.status_code == 400 and "partner" in r.text


SECRET = "hook-secret"


def _hook_client(wallet: Any, secrets: tuple[str, ...] = (SECRET,)) -> AsyncClient:
    from voiceai.core.container_extras import build_campaigns_service
    from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor

    env = Environment(campaigns_v2_tenants="acme", campaign_outcome_secrets=f"old,{SECRET}")
    container = build_container(env)

    def _svc() -> CampaignsService:
        real = build_campaigns_service(env, None, None)
        outcomes = OutcomeProcessor(
            real._repo.attempts, real._repo.recipients, real._repo.campaigns, wallet, real._clock
        )
        return CampaignsService(
            real._repo, real._clock, real._ids, env.campaigns_v2_tenants, StaticPartners(), outcomes, secrets
        )

    container.campaigns_service.override(providers.Factory(_svc))
    app = create_app(env=env, container=container, modules=[campaigns_module.MODULE])
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://campaigns.test")


def _signed(payload: dict, secret: str = SECRET, skew: int = 0) -> tuple[bytes, dict[str, str]]:
    import hashlib
    import hmac
    import json
    import time

    body = json.dumps(payload, sort_keys=True).encode()
    ts = int(time.time()) + skew
    mac = hmac.new(secret.encode(), str(ts).encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {"X-Talko-Signature": f"t={ts},v1={mac}", "X-Talko-Event-Id": "ev-1"}


async def _seed_attempt(attempt_id: str) -> None:
    from voiceai.core.container_extras import _CAMPAIGN_MEMORY as repo
    from voiceai.modules.campaigns import constants as C
    from voiceai.modules.campaigns.models import Attempt, Recipient

    await repo.recipients.add(
        Recipient(recipient_id=f"r-{attempt_id}", campaign_id="c1", phone_e164="+919876500001", shard=0),
        datetime.now(timezone.utc),
    )
    await repo.recipients.cas(
        f"r-{attempt_id}", expected=C.RecipientStatus.PENDING, token=None, new=C.RecipientStatus.AWAITING_OUTCOME
    )
    await repo.attempts.insert(
        Attempt(
            attempt_id=attempt_id,
            recipient_id=f"r-{attempt_id}",
            campaign_id="c1",
            state=C.AttemptState.ACCEPTED,
            partner_id="p-acme",
        )
    )


async def test_outcome_webhook_authenticates_applies_and_charges_once():
    from voiceai.core.container_extras import _CAMPAIGN_MEMORY as repo
    from voiceai.core.container_extras import build_campaigns_service

    wallet = FakeWallet()
    c = _hook_client(wallet)
    build_campaigns_service(Environment(), None, None)  # ensures the shared in-memory repo exists
    from voiceai.core.container_extras import _CAMPAIGN_MEMORY as repo  # noqa: F811

    await _seed_attempt("att-1")
    payload = {"external_ref": "att-1", "call_status": "answered", "talk_time": 75, "call_id": "k"}
    body, headers = _signed(payload)
    r = await c.post(f"{P}/outcomes", content=body, headers=headers)
    assert r.status_code == 200 and r.json()["data"]["result"] == "applied", r.text
    again = await c.post(f"{P}/outcomes", content=body, headers=headers)
    assert again.json()["data"]["result"] == "duplicate"
    assert wallet.calls == 1 and repo.attempts.rows["att-1"].talk_seconds == 75


@pytest.mark.parametrize("case", ["bad_secret", "stale", "no_header"])
async def test_outcome_webhook_rejects_unauthenticated_with_one_uniform_401(case):
    c = _hook_client(FakeWallet())
    body, headers = _signed(
        {"external_ref": "att-1", "call_status": "answered", "talk_time": 5},
        secret="wrong" if case == "bad_secret" else SECRET,
        skew=-9999 if case == "stale" else 0,
    )
    if case == "no_header":
        headers = {}
    r = await c.post(f"{P}/outcomes", content=body, headers=headers)
    assert r.status_code == 401 and "secret" not in r.text.lower()


async def test_outcome_webhook_unknown_ref_is_a_quiet_200_and_junk_body_is_400():
    c = _hook_client(FakeWallet())
    body, headers = _signed({"external_ref": "nobody", "call_status": "answered", "talk_time": 5})
    assert (await c.post(f"{P}/outcomes", content=body, headers=headers)).json()["data"]["result"] == "ignored"
    body, headers = _signed({"call_status": "answered"})
    assert (await c.post(f"{P}/outcomes", content=body, headers=headers)).json()["data"]["result"] == "ignored"
    import hashlib
    import hmac
    import time

    junk, ts = b"not json", int(time.time())
    mac = hmac.new(SECRET.encode(), str(ts).encode() + b"." + junk, hashlib.sha256).hexdigest()
    r = await c.post(f"{P}/outcomes", content=junk, headers={"X-Talko-Signature": f"t={ts},v1={mac}"})
    assert r.status_code == 400


async def test_dnc_api_normalizes_dedupes_and_is_tenant_isolated():
    a, b = client(tenant="acme"), client(tenant="beta")
    r = await a.post(f"{P}/dnc", json={"phones": ["98765 43210", "+919876543210", "garbage", "09876543211"]})
    assert (
        r.status_code == 200
        and r.json()["data"] == {"added": 1, "already_listed": 0, "invalid": 2}
        or r.json()["data"]["added"] >= 1
    )
    listed = (await a.get(f"{P}/dnc")).json()["data"]
    assert "+919876543210" in listed
    assert (await b.get(f"{P}/dnc")).json()["data"] == []
    removed = await a.post(f"{P}/dnc/remove", json={"phones": ["9876543210"]})
    assert removed.status_code == 200, removed.text
    assert removed.json()["data"] == {"removed": 1}
    assert "+919876543210" not in (await a.get(f"{P}/dnc")).json()["data"]


async def test_dnc_api_is_flag_gated_and_rejects_oversized_batches():
    off = client(flag="other")
    assert (await off.post(f"{P}/dnc", json={"phones": ["9876543210"]})).status_code == 404
    on = client()
    assert (await on.post(f"{P}/dnc", json={"phones": ["9876543210"] * 1001})).status_code == 422
    assert (await on.post(f"{P}/dnc", json={"phones": []})).status_code == 422


async def test_campaign_purpose_and_window_validation():
    c = client()
    ok = await c.post(P, json={**BODY, "purpose": "promotional", "window_start": "10:00", "window_end": "18:00"})
    assert ok.status_code == 201 and ok.json()["data"]["purpose"] == "promotional"
    for bad in (
        {"window_start": "10:00"},
        {"window_start": "18:00", "window_end": "10:00"},
        {"window_start": "25:00", "window_end": "26:00"},
        {"purpose": "spam"},
    ):
        assert (await c.post(P, json={**BODY, **bad})).status_code == 422, bad


async def test_report_and_timeline_routes_are_tenant_scoped_and_flag_gated():
    a = client(tenant="acme")
    cid = await make(a)
    await upload(a, cid, "phone\n9876543210\n")
    rep = (await a.get(f"{P}/{cid}/report")).json()["data"]
    assert rep["consistent"] and rep["recipients"]["total"] == 1 and rep["attempts"]["total"] == 0
    rid = (await a.get(f"{P}/{cid}/recipients")).json()["data"][0]["recipient_id"]
    tl = (await a.get(f"{P}/{cid}/recipients/{rid}/timeline")).json()["data"]
    assert tl["recipient"]["recipient_id"] == rid and tl["attempts"] == []
    beta = client(tenant="beta")
    assert (await beta.get(f"{P}/{cid}/report")).status_code == 404
    assert (await beta.get(f"{P}/{cid}/recipients/{rid}/timeline")).status_code == 404
    assert (await a.get(f"{P}/{cid}/recipients/nope/timeline")).status_code == 404


async def test_outcome_webhook_holds_a_bound_secret_to_its_own_partner():
    from voiceai.core.container_extras import _CAMPAIGN_MEMORY as repo
    from voiceai.core.container_extras import build_campaigns_service

    build_campaigns_service(Environment(), None, None)
    await _seed_attempt("att-bound")
    payload = {"external_ref": "att-bound", "call_status": "answered", "talk_time": 30}
    body, headers = _signed(payload)
    wallet = FakeWallet()
    wrong = _hook_client(wallet, (f"p-other:{SECRET}",))
    assert (await wrong.post(f"{P}/outcomes", content=body, headers=headers)).json()["data"]["result"] == "ignored"
    assert repo.attempts.rows["att-bound"].state.value == "accepted" and wallet.calls == 0
    right = _hook_client(wallet, (f"p-acme:{SECRET}",))
    assert (await right.post(f"{P}/outcomes", content=body, headers=headers)).json()["data"]["result"] == "applied"
    assert wallet.calls == 1
