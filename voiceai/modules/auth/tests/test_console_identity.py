"""ConsolePrincipalResolver tests: fake auth client + fake cache.

Mirrors the resolve_request_identity contract this replaces (see
AuthService.resolve_request_identity / test_service.py): both halves of the
tuple are None for anonymous callers, and a transport/server failure from
the auth client propagates rather than resolving to anonymous.
"""

import json

import pytest

from voiceai.modules.auth.console_identity import ConsolePrincipalResolver
from voiceai.modules.auth.models.principal import Principal


class FakeAuthClient:
    def __init__(self, *, validate_result=None, roles_result=None, raise_on_validate=None):
        self._validate_result = validate_result
        self._roles_result = roles_result or {}
        self._raise_on_validate = raise_on_validate
        self.validate_calls = []
        self.roles_calls = []

    async def validate_token(self, token):
        self.validate_calls.append(token)
        if self._raise_on_validate:
            raise self._raise_on_validate
        return self._validate_result

    async def get_user_roles(self, user_id):
        self.roles_calls.append(user_id)
        return self._roles_result


class FakeCache:
    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def delete(self, key):
        self.store.pop(key, None)
        return 1


@pytest.mark.asyncio
class TestResolveRequestIdentity:
    async def test_no_authorization_header_is_anonymous(self):
        resolver = ConsolePrincipalResolver(FakeAuthClient())
        context, principal = await resolver.resolve_request_identity(None, None, "req-1")
        assert context is None
        assert principal is None

    async def test_non_bearer_scheme_is_anonymous(self):
        resolver = ConsolePrincipalResolver(FakeAuthClient())
        context, principal = await resolver.resolve_request_identity(None, "Basic abc123", "req-1")
        assert context is None
        assert principal is None

    async def test_invalid_token_is_anonymous(self):
        auth_client = FakeAuthClient(validate_result=None)  # ValidateToken: is_active=False
        resolver = ConsolePrincipalResolver(auth_client)
        context, principal = await resolver.resolve_request_identity(None, "Bearer bad-token", "req-1")
        assert context is None
        assert principal is None

    async def test_valid_token_resolves_principal_and_context(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 0, "roles": "superadmin"},
        )
        resolver = ConsolePrincipalResolver(auth_client)

        context, principal = await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")

        assert isinstance(principal, Principal)
        assert principal.user_id == "u-1"
        assert principal.tenant_id == "p-1"
        assert principal.role == "owner"  # hierarchy 0 -> owner, per _console_hierarchy_to_role
        assert principal.auth_type == "session"
        assert context.tenant_id == "p-1"
        assert context.request_id == "req-1"
        assert context.principal_id == "u-1"

    async def test_missing_hierarchy_degrades_to_member(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={},  # GetUserRole came back empty
        )
        resolver = ConsolePrincipalResolver(auth_client)
        _, principal = await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")
        assert principal.role == "member"

    async def test_transport_failure_propagates_not_anonymous(self):
        """A console-core outage must 500, never silently resolve to anonymous."""
        auth_client = FakeAuthClient(raise_on_validate=ConnectionError("console-core unreachable"))
        resolver = ConsolePrincipalResolver(auth_client)

        with pytest.raises(ConnectionError):
            await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")


@pytest.mark.asyncio
class TestCaching:
    async def test_cache_hit_skips_grpc_calls(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 3, "roles": "member"},
        )
        cache = FakeCache()
        resolver = ConsolePrincipalResolver(auth_client, cache)

        await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")
        assert len(auth_client.validate_calls) == 1

        # Second call for the same token: served from cache, no new gRPC calls.
        _, principal = await resolver.resolve_request_identity(None, "Bearer good-token", "req-2")
        assert len(auth_client.validate_calls) == 1
        assert len(auth_client.roles_calls) == 1
        assert principal.user_id == "u-1"
        assert principal.tenant_id == "p-1"

    async def test_cache_miss_populates_cache(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 6, "roles": "viewer"},
        )
        cache = FakeCache()
        resolver = ConsolePrincipalResolver(auth_client, cache)

        await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")

        cached_raw = cache.store.get("auth:console_token:good-token")
        assert cached_raw is not None
        assert json.loads(cached_raw) == {"user_id": "u-1", "tenant_id": "p-1", "role": "viewer"}

    async def test_no_cache_configured_still_works(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 1, "roles": "admin"},
        )
        resolver = ConsolePrincipalResolver(auth_client, cache=None)
        _, principal = await resolver.resolve_request_identity(None, "Bearer good-token", "req-1")
        assert principal.user_id == "u-1"
