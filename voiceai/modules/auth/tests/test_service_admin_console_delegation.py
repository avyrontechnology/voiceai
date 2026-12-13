"""Phase B: service_admin's console-core delegation branches.

Covers invite/accept_invite/set_user_role/delete_user/change_password
when TALKO_CENTRAL_LOGIN is on and the relevant users already carry a
console-core identity (partner_id set) — the dual-path wiring added on
top of console-core's new write RPCs (CreateUser/ResetPassword/
UpdateUserRole/DeleteUser/CreateInvite/AcceptInvite).

Each test patches `get_environment` and `TalkoAuthServiceClient` at their
service_admin.py import sites (the client is imported locally inside each
delegating method), so no real gRPC channel is ever opened.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from grpc import StatusCode
from grpc.aio import AioRpcError

from voiceai.common.errors import ConflictError, InvalidRequestError
from voiceai.modules.auth.errors import AuthNotFoundError, ForbiddenError, InvalidCredentialsError, InviteInvalidError
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.models.user import User
from voiceai.modules.auth.service import AuthService, _StoreUserRepo
from voiceai.modules.auth.service_base import JwtSettings
from voiceai.modules.auth.services.token_service import DefaultTokenService
from voiceai.modules.auth.tests.conftest import _JWT
from voiceai.modules.auth.tests.test_service import FakeAuthStore, _owner_principal


def _make_service(store, jwt=_JWT):
    tokens = DefaultTokenService(jwt=jwt, store=store)
    users = _StoreUserRepo(store)
    return AuthService(store, jwt=jwt, tokens=tokens, users=users, limiter=None)


def _rpc_error(code: StatusCode) -> AioRpcError:
    return AioRpcError(code, MagicMock(), MagicMock())


async def _owner_with_partner(store: FakeAuthStore, partner_id: str = "11111111-1111-1111-1111-111111111111") -> User:
    owner = User(
        user_id="usr_owner1",
        email="owner@x.test",
        name="Owner",
        password_hash="",
        role="owner",
        partner_id=partner_id,
    )
    await store.save_user(owner)
    return owner


async def _member_with_partner(store: FakeAuthStore, partner_id: str = "11111111-1111-1111-1111-111111111111") -> User:
    member = User(
        user_id="usr_member1",
        email="member@x.test",
        name="Member",
        password_hash="",
        role="member",
        partner_id=partner_id,
    )
    await store.save_user(member)
    return member


def _patched_env(enabled: bool):
    env = MagicMock()
    env.talko_central_login = enabled
    return patch("voiceai.modules.auth.service_admin.get_environment", return_value=env)


def _patched_client(client: AsyncMock):
    return patch(
        "voiceai.modules.auth.adapters.console_grpc.TalkoAuthServiceClient",
        return_value=client,
    )


@pytest.mark.asyncio
class TestSetUserRoleDelegation:
    async def test_delegates_when_both_sides_matched(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = await _member_with_partner(store)

        client = AsyncMock()
        client.get_partner_roles = AsyncMock(
            return_value=[{"id": "role-admin", "hierarchy": 1, "is_active": True}]
        )
        client.update_user_role = AsyncMock(return_value={"user_id": target.user_id, "role_id": "role-admin"})

        with _patched_env(True), _patched_client(client):
            updated = await service.set_user_role(_owner_principal(owner), target.user_id, "admin")

        assert updated.role == "admin"
        client.update_user_role.assert_awaited_once_with(
            acting_user_id=owner.user_id, user_id=target.user_id, role_id="role-admin"
        )

    async def test_stays_local_when_target_unmatched(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = User(user_id="usr_local1", email="local@x.test", name="Local", password_hash="x", role="member")
        await store.save_user(target)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            updated = await service.set_user_role(_owner_principal(owner), target.user_id, "admin")

        assert updated.role == "admin"
        client.update_user_role.assert_not_awaited()

    async def test_permission_denied_maps_to_forbidden(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = await _member_with_partner(store)

        client = AsyncMock()
        client.get_partner_roles = AsyncMock(
            return_value=[{"id": "role-admin", "hierarchy": 1, "is_active": True}]
        )
        client.update_user_role = AsyncMock(side_effect=_rpc_error(StatusCode.PERMISSION_DENIED))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(ForbiddenError):
                await service.set_user_role(_owner_principal(owner), target.user_id, "admin")

        assert store.users[target.user_id].role == "member"  # untouched: console-core call failed first

    async def test_no_matching_role_raises_invalid_request(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = await _member_with_partner(store)

        client = AsyncMock()
        client.get_partner_roles = AsyncMock(return_value=[])

        with _patched_env(True), _patched_client(client):
            with pytest.raises(InvalidRequestError):
                await service.set_user_role(_owner_principal(owner), target.user_id, "admin")


@pytest.mark.asyncio
class TestDeleteUserDelegation:
    async def test_delegates_when_both_sides_matched(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = await _member_with_partner(store)

        client = AsyncMock()
        client.delete_user = AsyncMock(return_value="User deleted successfully")

        with _patched_env(True), _patched_client(client):
            await service.delete_user(_owner_principal(owner), target.user_id)

        assert target.user_id not in store.users
        client.delete_user.assert_awaited_once_with(acting_user_id=owner.user_id, user_id=target.user_id)

    async def test_not_found_in_console_core_maps_to_auth_not_found(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        target = await _member_with_partner(store)

        client = AsyncMock()
        client.delete_user = AsyncMock(side_effect=_rpc_error(StatusCode.NOT_FOUND))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(AuthNotFoundError):
                await service.delete_user(_owner_principal(owner), target.user_id)

        assert target.user_id in store.users  # untouched: console-core call failed first


@pytest.mark.asyncio
class TestChangePasswordDelegation:
    async def test_delegates_for_console_identified_user(self):
        store = FakeAuthStore()
        service = _make_service(store)
        user = await _owner_with_partner(store)
        principal = Principal(user_id=user.user_id, email=user.email, role=user.role, auth_type="session")

        client = AsyncMock()
        client.reset_password = AsyncMock(return_value="Password reset successfully")

        with _patched_env(True), _patched_client(client):
            tokens = await service.change_password(principal, "whatever-current", "New-Str0ng!Pass")

        assert tokens.access_token
        client.reset_password.assert_awaited_once_with(
            acting_user_id=user.user_id,
            email=user.email,
            current_password="whatever-current",
            new_password="New-Str0ng!Pass",
        )

    async def test_bad_current_password_maps_to_invalid_credentials(self):
        store = FakeAuthStore()
        service = _make_service(store)
        user = await _owner_with_partner(store)
        principal = Principal(user_id=user.user_id, email=user.email, role=user.role, auth_type="session")

        client = AsyncMock()
        client.reset_password = AsyncMock(side_effect=_rpc_error(StatusCode.FAILED_PRECONDITION))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(InvalidCredentialsError):
                await service.change_password(principal, "wrong-current", "New-Str0ng!Pass")

    async def test_stays_local_for_unmatched_user(self):
        from voiceai.modules.auth.static_methods import hash_password

        store = FakeAuthStore()
        service = _make_service(store)
        user = User(
            user_id="usr_local2", email="local2@x.test", name="Local", password_hash=hash_password("current-pass1"), role="owner"
        )
        await store.save_user(user)
        principal = Principal(user_id=user.user_id, email=user.email, role=user.role, auth_type="session")

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            await service.change_password(principal, "current-pass1", "New-Str0ng!Pass")

        client.reset_password.assert_not_awaited()


@pytest.mark.asyncio
class TestInviteDelegation:
    async def test_delegates_and_returns_remote_invite_without_local_save(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)

        client = AsyncMock()
        client.get_partner_roles = AsyncMock(
            return_value=[{"id": "role-member", "hierarchy": 4, "is_active": True}]
        )
        client.create_invite = AsyncMock(
            return_value={"invite_id": "cc-invite-1", "email": "new@x.test", "token": "raw-remote-token", "expires_at": "123"}
        )

        with _patched_env(True), _patched_client(client):
            invite, token = await service.invite(_owner_principal(owner), "new@x.test", "New", "member")

        assert token == "raw-remote-token"
        assert invite.email == "new@x.test"
        assert invite.invite_id == "cc-invite-1"
        # Nothing saved locally for a delegated invite — console-core is
        # the sole source of truth for it (list_invites fetches it live).
        assert invite.invite_id not in store.invites

    async def test_stays_local_when_inviter_unmatched(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = User(user_id="usr_owner2", email="owner2@x.test", name="Owner", password_hash="x", role="owner")
        await store.save_user(owner)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            invite, token = await service.invite(_owner_principal(owner), "new2@x.test", "New", "member")

        assert invite.token_hash  # a real local hash, not the empty string a delegated invite gets
        assert invite.invite_id in store.invites
        client.create_invite.assert_not_awaited()


@pytest.mark.asyncio
class TestAcceptInviteDelegation:
    async def test_redeems_via_console_core_when_no_local_match(self):
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.accept_invite = AsyncMock(
            return_value={
                "user_id": "cc-user-1",
                "name": "Invitee",
                "email": "invitee@x.test",
                "partner_id": "11111111-1111-1111-1111-111111111111",
                "role_id": "role-member",
            }
        )
        client.get_partner_roles = AsyncMock(
            return_value=[{"id": "role-member", "hierarchy": 4, "is_active": True}]
        )

        with _patched_env(True), _patched_client(client):
            user, tokens = await service.accept_invite("remote-token", None, "Str0ng!Pass1", "+919988776655")

        assert user.email == "invitee@x.test"
        assert user.partner_id == "11111111-1111-1111-1111-111111111111"
        assert user.role == "member"  # hierarchy 4 falls in the h<=5 "member" band
        assert tokens.access_token

    async def test_requires_phone_number_when_delegating(self):
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            with pytest.raises(InvalidRequestError):
                await service.accept_invite("remote-token", None, "Str0ng!Pass1", None)

    async def test_invalid_remote_token_raises_invite_invalid(self):
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.accept_invite = AsyncMock(side_effect=_rpc_error(StatusCode.FAILED_PRECONDITION))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(InviteInvalidError):
                await service.accept_invite("bad-token", None, "Str0ng!Pass1", "+919988776655")

    async def test_local_invite_still_redeemable_when_delegation_on(self):
        """An invite issued before delegation was turned on (or while off)
        stays redeemable locally even once TALKO_CENTRAL_LOGIN is on."""
        from datetime import timedelta
        from voiceai.common.datetime_utils import utc_now
        from voiceai.modules.auth import constants as C
        from voiceai.modules.auth.models.invite import Invite
        from voiceai.modules.auth.static_methods import new_token, token_hash

        store = FakeAuthStore()
        service = _make_service(store)
        raw = new_token()
        invite = Invite(
            invite_id="inv_local1",
            email="locally-invited@x.test",
            name="Local Invitee",
            role="member",
            org_id="default",
            token_hash=token_hash(raw),
            expires_at=utc_now() + timedelta(seconds=C.INVITE_TTL_S),
        )
        await store.save_invite(invite)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            user, _ = await service.accept_invite(raw, None, "Str0ng!Pass1")

        assert user.email == "locally-invited@x.test"
        client.accept_invite.assert_not_awaited()


@pytest.mark.asyncio
class TestListInvitesDelegation:
    async def test_merges_local_and_remote_pending_invites(self):
        from datetime import timedelta
        from voiceai.common.datetime_utils import utc_now
        from voiceai.modules.auth import constants as C
        from voiceai.modules.auth.models.invite import Invite
        from voiceai.modules.auth.static_methods import new_token, token_hash

        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        local_invite = Invite(
            invite_id="inv_local1",
            email="local@x.test",
            name="Local",
            role="member",
            org_id=owner.org_id,
            token_hash=token_hash(new_token()),
            expires_at=utc_now() + timedelta(seconds=C.INVITE_TTL_S),
        )
        await store.save_invite(local_invite)

        client = AsyncMock()
        client.list_invites = AsyncMock(
            return_value=[
                {"id": "cc-invite-1", "email": "remote@x.test", "name": "Remote", "role_id": "role-member",
                 "expires_at": "9999999999999", "accepted": False},
                {"id": "cc-invite-2", "email": "already-accepted@x.test", "name": "", "role_id": "role-member",
                 "expires_at": "9999999999999", "accepted": True},
            ]
        )
        client.get_partner_roles = AsyncMock(
            return_value=[{"id": "role-member", "hierarchy": 4, "is_active": True}]
        )

        with _patched_env(True), _patched_client(client):
            invites = await service.list_invites(_owner_principal(owner))

        emails = {i.email for i in invites}
        assert emails == {"local@x.test", "remote@x.test"}  # accepted remote invite excluded

    async def test_degrades_to_local_only_on_console_core_error(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)

        client = AsyncMock()
        client.list_invites = AsyncMock(side_effect=_rpc_error(StatusCode.INTERNAL))

        with _patched_env(True), _patched_client(client):
            invites = await service.list_invites(_owner_principal(owner))  # does not raise

        assert invites == []

    async def test_stays_local_only_when_caller_unmatched(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = User(user_id="usr_owner3", email="owner3@x.test", name="Owner", password_hash="x", role="owner")
        await store.save_user(owner)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            await service.list_invites(_owner_principal(owner))

        client.list_invites.assert_not_awaited()


@pytest.mark.asyncio
class TestDeleteInviteDelegation:
    async def test_deletes_local_invite_without_calling_console_core(self):
        from datetime import timedelta
        from voiceai.common.datetime_utils import utc_now
        from voiceai.modules.auth import constants as C
        from voiceai.modules.auth.models.invite import Invite
        from voiceai.modules.auth.static_methods import new_token, token_hash

        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)
        local_invite = Invite(
            invite_id="inv_local1",
            email="local@x.test",
            name="Local",
            role="member",
            org_id=owner.org_id,
            token_hash=token_hash(new_token()),
            expires_at=utc_now() + timedelta(seconds=C.INVITE_TTL_S),
        )
        await store.save_invite(local_invite)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            await service.delete_invite(_owner_principal(owner), "inv_local1")

        assert "inv_local1" not in store.invites
        client.revoke_invite.assert_not_awaited()

    async def test_delegates_when_no_local_match(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)

        client = AsyncMock()
        client.revoke_invite = AsyncMock(return_value="Invite revoked successfully")

        with _patched_env(True), _patched_client(client):
            await service.delete_invite(_owner_principal(owner), "cc-invite-1")

        client.revoke_invite.assert_awaited_once_with(acting_user_id=owner.user_id, invite_id="cc-invite-1")

    async def test_not_found_anywhere_raises_auth_not_found(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = await _owner_with_partner(store)

        client = AsyncMock()
        client.revoke_invite = AsyncMock(side_effect=_rpc_error(StatusCode.NOT_FOUND))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(AuthNotFoundError):
                await service.delete_invite(_owner_principal(owner), "cc-invite-missing")

    async def test_stays_local_only_when_caller_unmatched_and_raises_not_found(self):
        store = FakeAuthStore()
        service = _make_service(store)
        owner = User(user_id="usr_owner4", email="owner4@x.test", name="Owner", password_hash="x", role="owner")
        await store.save_user(owner)

        client = AsyncMock()
        with _patched_env(True), _patched_client(client):
            with pytest.raises(AuthNotFoundError):
                await service.delete_invite(_owner_principal(owner), "whatever-id")

        client.revoke_invite.assert_not_awaited()
