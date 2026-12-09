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


class FakeApiKeyClient:
    def __init__(self, *, validate_result=None):
        self._validate_result = validate_result
        self.validate_calls = []

    async def validate_api_key(self, key):
        self.validate_calls.append(key)
        return self._validate_result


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
        context, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")
        assert context is None
        assert principal is None

    async def test_valid_token_resolves_principal_and_context(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 0, "roles": "superadmin"},
        )
        resolver = ConsolePrincipalResolver(auth_client)

        context, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")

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
        _, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")
        assert principal.role == "member"

    async def test_transport_failure_propagates_not_anonymous(self):
        """A console-core outage must 500, never silently resolve to anonymous."""
        auth_client = FakeAuthClient(raise_on_validate=ConnectionError("console-core unreachable"))
        resolver = ConsolePrincipalResolver(auth_client)

        with pytest.raises(ConnectionError):
            await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")


@pytest.mark.asyncio
class TestCaching:
    async def test_cache_hit_skips_grpc_calls(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 3, "roles": "member"},
        )
        cache = FakeCache()
        resolver = ConsolePrincipalResolver(auth_client, cache)

        await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")
        assert len(auth_client.validate_calls) == 1

        # Second call for the same token: served from cache, no new gRPC calls.
        _, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-2")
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

        await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")

        cached_raw = cache.store.get("auth:console_token:a.b.c")
        assert cached_raw is not None
        assert json.loads(cached_raw) == {
            "user_id": "u-1",
            "tenant_id": "p-1",
            "role": "viewer",
            "auth_type": "session",
            "scopes": [],
            "key_id": None,
        }

    async def test_no_cache_configured_still_works(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 1, "roles": "admin"},
        )
        resolver = ConsolePrincipalResolver(auth_client, cache=None)
        _, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")
        assert principal.user_id == "u-1"


@pytest.mark.asyncio
class TestApiKeyResolution:
    """Opaque (no dots) secrets route to ApiKeyService, not ValidateToken —
    same dispatch rule AuthService.authenticate already uses locally."""

    async def test_valid_key_resolves_scoped_principal(self):
        api_key_client = FakeApiKeyClient(
            validate_result={
                "id": "key-1",
                "partner_id": "p-1",
                "is_active": True,
                "scopes": ["platform:read", "calls:write"],
                "user_context": '{"user_id": "u-1"}',
            }
        )
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=api_key_client)

        context, principal = await resolver.resolve_request_identity(None, "Bearer tkp_live_abc", "req-1")

        assert principal.auth_type == "key"
        assert principal.tenant_id == "p-1"
        assert principal.key_id == "key-1"
        assert principal.user_id == "u-1"
        assert principal.scopes == ["platform:read", "calls:write"]
        # effective_scopes() for a key reads .scopes verbatim, not role-derived.
        assert principal.has_scope("platform:read") is True
        assert principal.has_scope("platform:write") is False
        assert context.tenant_id == "p-1"

    async def test_invalid_key_is_anonymous(self):
        api_key_client = FakeApiKeyClient(validate_result=None)
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=api_key_client)
        context, principal = await resolver.resolve_request_identity(None, "Bearer bad-key", "req-1")
        assert context is None
        assert principal is None

    async def test_no_api_key_client_configured_is_anonymous_not_an_error(self):
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=None)
        context, principal = await resolver.resolve_request_identity(None, "Bearer some-key", "req-1")
        assert context is None
        assert principal is None

    async def test_malformed_user_context_degrades_to_no_user_id(self):
        api_key_client = FakeApiKeyClient(
            validate_result={
                "id": "key-1",
                "partner_id": "p-1",
                "is_active": True,
                "scopes": [],
                "user_context": "not json",
            }
        )
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=api_key_client)
        _, principal = await resolver.resolve_request_identity(None, "Bearer some-key", "req-1")
        assert principal.user_id is None

    async def test_wildcard_scope_satisfies_role_check(self):
        """has_role() for a key falls back to the literal "*" wildcard scope."""
        api_key_client = FakeApiKeyClient(
            validate_result={"id": "key-1", "partner_id": "p-1", "is_active": True, "scopes": ["*"]}
        )
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=api_key_client)
        _, principal = await resolver.resolve_request_identity(None, "Bearer owner-key", "req-1")
        assert principal.has_role("owner") is True

    async def test_jwt_shaped_secret_never_reaches_the_api_key_client(self):
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 1},
        )
        api_key_client = FakeApiKeyClient(validate_result=None)
        resolver = ConsolePrincipalResolver(auth_client, api_key_client=api_key_client)

        await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")

        assert len(auth_client.validate_calls) == 1
        assert api_key_client.validate_calls == []

    async def test_opaque_secret_never_reaches_validate_token(self):
        auth_client = FakeAuthClient(validate_result=None)
        api_key_client = FakeApiKeyClient(
            validate_result={"id": "key-1", "partner_id": "p-1", "is_active": True, "scopes": []}
        )
        resolver = ConsolePrincipalResolver(auth_client, api_key_client=api_key_client)

        await resolver.resolve_request_identity(None, "Bearer opaque-secret", "req-1")

        assert auth_client.validate_calls == []
        assert len(api_key_client.validate_calls) == 1
