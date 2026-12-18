"""Spec 0083: user/invite administration is tenant-scoped, not org-scoped.

Every Obotaai user shares `org_id="default"`, so the old org filter let an owner
in one partner list, re-role, or delete users of every other partner.
"""

from __future__ import annotations

import pytest

from voiceai.modules.auth.errors import AuthNotFoundError
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.models.user import User
from voiceai.modules.auth.tests.test_login_console_delegation import _make_service
from voiceai.modules.auth.tests.test_service import FakeAuthStore


def _user(uid: str, tenant: str | None, role: str = "owner") -> User:
    return User(
        user_id=uid, email=f"{uid}@x.test", password_hash="", role=role, org_id="default", tenant_id=tenant
    )


def _principal(user: User) -> Principal:
    return Principal(
        user_id=user.user_id,
        email=user.email,
        org_id=user.org_id,
        tenant_id=user.tenant_id or "default",
        role=user.role,
    )


async def _setup():
    store = FakeAuthStore()
    a1, a2, b1, legacy = _user("a1", "T_A"), _user("a2", "T_A", "member"), _user("b1", "T_B"), _user("old", None)
    for u in (a1, a2, b1, legacy):
        store.users[u.user_id] = u
    return store, _make_service(store), a1, a2, b1, legacy


@pytest.mark.asyncio
async def test_list_users_only_returns_callers_tenant() -> None:
    _, service, a1, a2, _b1, _legacy = await _setup()
    listed = await service.list_users(_principal(a1))
    assert {u.user_id for u in listed} == {"a1", "a2"}


@pytest.mark.asyncio
async def test_legacy_users_are_not_visible_to_a_partner_tenant_and_vice_versa() -> None:
    _, service, a1, _a2, _b1, legacy = await _setup()
    assert "old" not in {u.user_id for u in await service.list_users(_principal(a1))}
    assert {u.user_id for u in await service.list_users(_principal(legacy))} == {"old"}


@pytest.mark.asyncio
async def test_cannot_change_role_of_another_tenants_user() -> None:
    _, service, a1, _a2, _b1, _legacy = await _setup()
    with pytest.raises(AuthNotFoundError):
        await service.set_user_role(_principal(a1), "b1", "viewer")


@pytest.mark.asyncio
async def test_cannot_delete_another_tenants_user() -> None:
    store, service, a1, _a2, _b1, _legacy = await _setup()
    with pytest.raises(AuthNotFoundError):
        await service.delete_user(_principal(a1), "b1")
    assert store.users["b1"].disabled is False


@pytest.mark.asyncio
async def test_can_change_role_within_own_tenant() -> None:
    _, service, a1, _a2, _b1, _legacy = await _setup()
    updated = await service.set_user_role(_principal(a1), "a2", "admin")
    assert updated.role == "admin"
