"""Contract tests for self-hosted auth: signup/login, invites, RBAC, keys.

Runs against the platform app with MemoryStore (no engine deps).
Execute with --noconftest: the shared conftest pulls the engine chain,
which minimal envs do not install.

Since spec 0006 E4 the legacy `/auth` routes are dark: these contracts drive
the cut-over controller at `/api/v1/auth` (enveloped) mounted on the same
platform app — same statuses, same details, same payloads inside `data`.
"""

from types import SimpleNamespace

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from tests.auth_helpers import build_platform_test_app, signup_owner

AUTH = "/api/v1/auth"


@pytest_asyncio.fixture
async def ctx():
    app = build_platform_test_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield SimpleNamespace(app=app, client=client)


def fresh_client(app):
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


async def test_signup_closes_after_first_user(ctx):
    await signup_owner(ctx.client)
    resp = await ctx.client.post(f"{AUTH}/signup", json={"email": "second@acme.test", "password": "correct-horse-1"})
    assert resp.status_code == 403


async def test_login_and_me_roundtrip(ctx):
    await signup_owner(ctx.client)
    me = await ctx.client.get(f"{AUTH}/me")
    assert me.status_code == 200
    assert me.json()["data"]["user"]["email"] == "owner@acme.test"
    assert "*" in me.json()["data"]["scopes"]

    # Wrong password is a flat 401 (no user enumeration).
    bad = await ctx.client.post(f"{AUTH}/login", json={"email": "owner@acme.test", "password": "wrong-password"})
    assert bad.status_code == 401


async def test_me_without_session_is_401(ctx):
    await signup_owner(ctx.client)
    async with fresh_client(ctx.app) as anon:
        assert (await anon.get(f"{AUTH}/me")).status_code == 401
        assert (await anon.get("/api/v1/webhooks")).status_code == 401


async def test_invite_accept_and_role_gates(ctx):
    await signup_owner(ctx.client)

    invite = await ctx.client.post(f"{AUTH}/invite", json={"email": "member@acme.test", "role": "member"})
    assert invite.status_code == 201, invite.text
    token = invite.json()["data"]["token"]

    async with fresh_client(ctx.app) as member:
        accepted = await member.post(
            f"{AUTH}/accept", json={"token": token, "name": "Member", "password": "correct-horse-2"}
        )
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["data"]["user"]["role"] == "member"

        # Members write platform resources...
        hook = await member.post("/api/v1/webhooks", json={"url": "https://example.test/hook"})
        assert hook.status_code == 201, hook.text
        # ...but cannot manage users or keys.
        assert (await member.post(f"{AUTH}/invite", json={"email": "x@y.test"})).status_code in (401, 403)
        assert (await member.get(f"{AUTH}/users")).status_code == 403
        assert (await member.post("/api/v1/api-keys", json={"name": "k"})).status_code == 403

    # Reusing the token fails.
    async with fresh_client(ctx.app) as other:
        again = await other.post(f"{AUTH}/accept", json={"token": token, "password": "correct-horse-3"})
        assert again.status_code == 400


async def test_non_owner_cannot_invite_admin(ctx):
    await signup_owner(ctx.client)
    invite = await ctx.client.post(f"{AUTH}/invite", json={"email": "admin@acme.test", "role": "admin"})
    token = invite.json()["data"]["token"]
    async with fresh_client(ctx.app) as admin:
        await admin.post(f"{AUTH}/accept", json={"token": token, "password": "correct-horse-6"})
        # Admins may invite members but never owners/admins.
        assert (await admin.post(f"{AUTH}/invite", json={"email": "o2@acme.test", "role": "owner"})).status_code == 403
        ok = await admin.post(f"{AUTH}/invite", json={"email": "m2@acme.test", "role": "member"})
        assert ok.status_code == 201


async def test_viewer_is_read_only(ctx):
    await signup_owner(ctx.client)
    invite = await ctx.client.post(f"{AUTH}/invite", json={"email": "viewer@acme.test", "role": "viewer"})
    token = invite.json()["data"]["token"]
    async with fresh_client(ctx.app) as viewer:
        accepted = await viewer.post(f"{AUTH}/accept", json={"token": token, "password": "correct-horse-4"})
        assert accepted.status_code == 201
        assert (await viewer.get("/api/v1/webhooks")).status_code == 200
        assert (await viewer.get("/api/v1/batches")).status_code == 200
        assert (await viewer.post("/api/v1/webhooks", json={"url": "https://example.test/h"})).status_code == 403
        assert (
            await viewer.post(
                "/api/v1/calls/simulate",
                json={"agent_id": "a", "to_number": "+911234567890"},
            )
        ).status_code == 403
        assert (await viewer.post(f"{AUTH}/ws-ticket")).status_code == 403


async def test_api_key_scopes(ctx):
    await signup_owner(ctx.client)
    created = await ctx.client.post("/api/v1/api-keys", json={"name": "ci", "scopes": ["batches:read"]})
    assert created.status_code == 201, created.text
    secret = created.json()["key"]
    assert secret.startswith(created.json()["prefix"])

    async with fresh_client(ctx.app) as keyed:
        ok = await keyed.get("/api/v1/batches", headers={"Authorization": f"Bearer {secret}"})
        assert ok.status_code == 200
        denied = await keyed.post(
            "/api/v1/batches",
            json={"agent_id": "a", "name": "n", "entries": [{"to_number": "+91"}]},
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert denied.status_code == 403
        bad = await keyed.get("/api/v1/batches", headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401


async def test_reset_is_owner_only_and_preserves_users(ctx):
    await signup_owner(ctx.client)
    invite = await ctx.client.post(f"{AUTH}/invite", json={"email": "member@acme.test", "role": "member"})
    token = invite.json()["data"]["token"]
    async with fresh_client(ctx.app) as member:
        await member.post(f"{AUTH}/accept", json={"token": token, "password": "correct-horse-2"})
        assert (await member.post("/api/v1/organization/reset")).status_code == 403

    wiped = await ctx.client.post("/api/v1/organization/reset")
    assert wiped.status_code == 200
    assert (await ctx.client.get(f"{AUTH}/me")).status_code == 200
    users = await ctx.client.get(f"{AUTH}/users")
    assert users.status_code == 200
    assert {u["email"] for u in users.json()["data"]["users"]} == {"owner@acme.test", "member@acme.test"}


async def test_owner_safety_guards(ctx):
    owner = await signup_owner(ctx.client)
    # Nobody can touch their own role, even the sole owner.
    assert (await ctx.client.put(f"{AUTH}/users/{owner['user_id']}/role", json={"role": "member"})).status_code == 400
    assert (await ctx.client.delete(f"{AUTH}/users/{owner['user_id']}")).status_code == 400

    # With a second owner present, demoting one of them works...
    invite = await ctx.client.post(f"{AUTH}/invite", json={"email": "owner2@acme.test", "role": "owner"})
    owner2_id = None
    async with fresh_client(ctx.app) as second:
        accepted = await second.post(
            f"{AUTH}/accept", json={"token": invite.json()["data"]["token"], "password": "correct-horse-5"}
        )
        assert accepted.status_code == 201
        owner2_id = accepted.json()["data"]["user"]["user_id"]
    demote = await ctx.client.put(f"{AUTH}/users/{owner2_id}/role", json={"role": "admin"})
    assert demote.status_code == 200
    # ...and the demoted admin can no longer touch roles.
    async with fresh_client(ctx.app) as second:
        await second.post(f"{AUTH}/login", json={"email": "owner2@acme.test", "password": "correct-horse-5"})
        assert (await second.put(f"{AUTH}/users/{owner['user_id']}/role", json={"role": "viewer"})).status_code == 403


async def test_unauthenticated_requests_are_rejected(ctx):
    # Regression guard: every router requires a principal. Spot-check one
    # read, one write and the destructive reset without any credentials.
    await signup_owner(ctx.client)
    async with fresh_client(ctx.app) as anon:
        assert (await anon.get("/api/v1/templates")).status_code == 401
        assert (await anon.get(f"{AUTH}/me")).status_code == 401
        assert (await anon.post("/api/v1/organization/reset")).status_code == 401
        assert (await anon.post("/api/v1/calls/simulate", json={"agent_id": "a", "to_number": "+91"})).status_code == 401


async def test_logout_kills_session(ctx):
    await signup_owner(ctx.client)
    assert (await ctx.client.get(f"{AUTH}/me")).status_code == 200
    assert (await ctx.client.post(f"{AUTH}/logout")).status_code == 200
    assert (await ctx.client.get(f"{AUTH}/me")).status_code == 401


async def test_keys_are_created_listed_and_revoked_centrally_never_locally(ctx):
    """spec 0090: with central issuance on, the engine's own store is never touched."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from voiceai.platform import router as platform_router

    await signup_owner(ctx.client)
    central = MagicMock()
    central.enabled.return_value = True
    central.OBOTAAI_AUDIENCE = "obotaai"
    central.TALKO_AUDIENCE = "talko"
    central.FULL_ACCESS_SCOPE = "*"
    central.issue_key = AsyncMock(
        return_value={"key_id": "ck1", "key": "ck_live_secret", "key_prefix": "ck_live_ab", "partner_id": "p"}
    )
    central.list_keys = AsyncMock(return_value=[{"key_id": "ck1", "name": "n", "prefix": "ck_live_ab", "scopes": []}])
    central.to_api_key = platform_router.central_issuance.to_api_key
    central.revoke_key = AsyncMock(return_value=True)
    with patch.object(platform_router, "central_issuance", central):
        created = await ctx.client.post("/api/v1/api-keys", json={"name": "n", "scopes": ["batches:read"]})
        assert created.status_code == 201 and created.json()["key"] == "ck_live_secret"
        assert central.issue_key.call_args.kwargs["user_email"]
        kw = central.issue_key.call_args.kwargs
        assert kw["audiences"] == ["obotaai", "talko"]  # one key, both products
        await ctx.client.post("/api/v1/api-keys", json={"name": "all", "scopes": []})
        assert central.issue_key.call_args.kwargs["scopes"] == ["*"]  # empty = full access
        listed = await ctx.client.get("/api/v1/api-keys")
        assert [k["key_id"] for k in listed.json()["api_keys"]] == ["ck1"]
        assert (await ctx.client.delete("/api/v1/api-keys/ck1")).status_code == 200
        central.revoke_key.return_value = False
        assert (await ctx.client.delete("/api/v1/api-keys/ck1")).status_code == 404
        central.issue_key.side_effect = RuntimeError("down")
        failed = await ctx.client.post("/api/v1/api-keys", json={"name": "n", "scopes": []})
        assert failed.status_code == 502  # no silent local fallback
    assert (await ctx.client.get("/api/v1/api-keys")).json()["api_keys"] == []  # local store untouched
