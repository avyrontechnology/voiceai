"""Centralized login's own Obotaai-enablement gate (console-core TalkoLogin).

Console-core's TalkoLoginResponse carries `is_obotaai_enabled` -- the AND of
the user's own and their partner's Obotaai config flags. `AuthService.login`
must honor it the same way it already honors `is_active`: either one being
false denies the login outright, rather than only killing the account's
*current* session (that enforcement already existed for console-core's own
JWT claim, but never reached Obotaai's own, independent login path).

Each test patches `get_environment` and `TalkoAuthServiceClient` at their
`voiceai.modules.auth.service` / `...adapters.console_grpc` import sites, so
no real gRPC channel is ever opened, matching
`test_service_admin_console_delegation.py`'s established pattern.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voiceai.modules.auth.errors import ForbiddenError
from voiceai.modules.auth.service import AuthService, _StoreUserRepo
from voiceai.modules.auth.service_base import JwtSettings
from voiceai.modules.auth.services.token_service import DefaultTokenService
from voiceai.modules.auth.tests.conftest import _JWT
from voiceai.modules.auth.tests.test_service import FakeAuthStore


def _make_service(store, jwt=_JWT):
    tokens = DefaultTokenService(jwt=jwt, store=store)
    users = _StoreUserRepo(store)
    return AuthService(store, jwt=jwt, tokens=tokens, users=users, limiter=None)


def _patched_env(enabled: bool):
    env = MagicMock()
    env.talko_central_login = enabled
    return patch("voiceai.modules.auth.service.get_environment", return_value=env)


def _patched_client(client: AsyncMock):
    return patch(
        "voiceai.modules.auth.adapters.console_grpc.TalkoAuthServiceClient",
        return_value=client,
    )


def _profile(**overrides) -> dict:
    base = {
        "user_id": "usr_console1",
        "partner_id": "11111111-1111-1111-1111-111111111111",
        "role_hierarchy": 1,
        "email": "member@x.test",
        "name": "Member",
        "is_active": True,
        "is_obotaai_enabled": True,
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
class TestLoginObotaaiGate:
    async def test_logs_in_when_console_core_enables_obotaai(self):
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.talko_login = AsyncMock(return_value=_profile())

        with _patched_env(True), _patched_client(client):
            user, tokens = await service.login("member@x.test", "whatever", False, client_ip="10.0.0.1")

        assert user.disabled is False
        assert tokens.access_token

    async def test_denies_login_when_per_user_obotaai_flag_is_off(self):
        """Partner-wide enable must not override a user's own disabled flag."""
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.talko_login = AsyncMock(return_value=_profile(is_obotaai_enabled=False))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(ForbiddenError):
                await service.login("member@x.test", "whatever", False, client_ip="10.0.0.2")

        assert store.users["usr_console1"].disabled is True
        assert [e.type for e in store.events].count("login_failed") == 1

    async def test_denies_login_for_an_already_synced_user_when_flag_flips_off(self):
        """A previously-enabled, already-cached local user must be re-denied
        the moment console-core's flag flips, not just a brand-new one."""
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.talko_login = AsyncMock(return_value=_profile())
        with _patched_env(True), _patched_client(client):
            await service.login("member@x.test", "whatever", False, client_ip="10.0.0.3")
        assert store.users["usr_console1"].disabled is False

        client.talko_login = AsyncMock(return_value=_profile(is_obotaai_enabled=False))
        with _patched_env(True), _patched_client(client):
            with pytest.raises(ForbiddenError):
                await service.login("member@x.test", "whatever", False, client_ip="10.0.0.4")

        assert store.users["usr_console1"].disabled is True

    async def test_account_disabled_takes_priority_over_obotaai_flag_message(self):
        """is_active=False alone is still enough to deny -- same gate, either cause."""
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.talko_login = AsyncMock(return_value=_profile(is_active=False, is_obotaai_enabled=True))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(ForbiddenError):
                await service.login("member@x.test", "whatever", False, client_ip="10.0.0.5")

    async def test_forbidden_never_falls_through_to_local_auth(self):
        """A real console-core denial must not be swallowed as a transport
        failure -- local fallback has no password for a central-login user."""
        store = FakeAuthStore()
        service = _make_service(store)

        client = AsyncMock()
        client.talko_login = AsyncMock(return_value=_profile(is_obotaai_enabled=False))

        with _patched_env(True), _patched_client(client):
            with pytest.raises(ForbiddenError):
                await service.login("member@x.test", "whatever", False, client_ip="10.0.0.6")

        # If it had fallen through, this would be InvalidCredentialsError instead
        # (empty local password_hash never verifies) -- asserting the type above
        # already proves it didn't, and no second login_failed event got logged.
        assert [e.type for e in store.events].count("login_failed") == 1
