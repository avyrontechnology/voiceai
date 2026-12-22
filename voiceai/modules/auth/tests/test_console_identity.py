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
            "partner_id": "p-1",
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

    @pytest.mark.parametrize(
        "audiences, accepted",
        [(["obotaai"], True), (["talko", "obotaai"], True), ([], True), (None, True), (["talko"], False)],
    )
    async def test_central_key_audience_is_enforced(self, audiences, accepted):
        """spec-0090: a ck_ key issued for other products is refused here; legacy keys (no audiences) pass."""
        result = {"id": "k", "partner_id": "p-1", "is_active": True, "scopes": ["platform:read"], "user_context": ""}
        if audiences is not None:
            result["audiences"] = audiences
        resolver = ConsolePrincipalResolver(FakeAuthClient(), api_key_client=FakeApiKeyClient(validate_result=result))

        _, principal = await resolver.resolve_request_identity(None, "Bearer ck_live_abc", "req-1")

        assert (principal is not None) is accepted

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


class FakeLocalResolver:
    """Stands in for AuthService's resolve_caller(session_token, authorization)."""

    def __init__(self, *, principal=None, raise_on_call=None, owns_jwt_signature=False):
        self._principal = principal
        self._raise_on_call = raise_on_call
        self._owns_jwt_signature = owns_jwt_signature
        self.calls: list[tuple[str | None, str | None]] = []

    async def resolve_caller(self, session_token, authorization):
        self.calls.append((session_token, authorization))
        if self._raise_on_call:
            raise self._raise_on_call
        return self._principal

    async def owns_bearer_jwt_signature(self, authorization):
        return self._owns_jwt_signature


@pytest.mark.asyncio
class TestLocalFallback:
    """ConsolePrincipalResolver tries the local AuthService first (the only
    way a session cookie or a locally-minted JWT can ever resolve), then
    falls back to console-core — see the module docstring."""

    async def test_no_local_resolver_configured_goes_straight_to_console(self):
        """Omitting local_resolver preserves the original bearer-only behavior."""
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-1", "partner_id": "p-1", "is_active": True},
            roles_result={"hierarchy": 1},
        )
        resolver = ConsolePrincipalResolver(auth_client)
        _, principal = await resolver.resolve_request_identity("some-cookie", "Bearer a.b.c", "req-1")
        assert principal.user_id == "u-1"

    async def test_session_cookie_resolves_locally_without_touching_console(self):
        local = FakeLocalResolver(principal=Principal(user_id="u-1", email="a@b.com", tenant_id="p-1"))
        auth_client = FakeAuthClient()
        resolver = ConsolePrincipalResolver(auth_client, local_resolver=local)

        context, principal = await resolver.resolve_request_identity("local-session-cookie", None, "req-1")

        assert principal.user_id == "u-1"
        assert context.tenant_id == "p-1"
        assert local.calls == [("local-session-cookie", None)]
        assert auth_client.validate_calls == []

    async def test_locally_minted_bearer_jwt_resolves_locally_without_touching_console(self):
        local = FakeLocalResolver(principal=Principal(user_id="u-2", email="x@y.com", tenant_id="p-2"))
        auth_client = FakeAuthClient()
        resolver = ConsolePrincipalResolver(auth_client, local_resolver=local)

        _, principal = await resolver.resolve_request_identity(None, "Bearer local.jwt.token", "req-1")

        assert principal.user_id == "u-2"
        assert auth_client.validate_calls == []

    async def test_falls_back_to_console_when_local_does_not_recognize_the_credential(self):
        local = FakeLocalResolver(principal=None)
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-3", "partner_id": "p-3", "is_active": True},
            roles_result={"hierarchy": 1},
        )
        resolver = ConsolePrincipalResolver(auth_client, local_resolver=local)

        _, principal = await resolver.resolve_request_identity(None, "Bearer console.issued.jwt", "req-1")

        assert principal.user_id == "u-3"
        assert local.calls == [(None, "Bearer console.issued.jwt")]
        assert len(auth_client.validate_calls) == 1

    async def test_a_revoked_local_jwt_never_falls_back_to_console(self):
        """Unmistakably ours (signature verifies) but currently invalid (e.g.
        revoked after logout) is a final verdict — retrying console-core
        would turn a clean 401 into a 500 on any console-core outage."""
        local = FakeLocalResolver(principal=None, owns_jwt_signature=True)
        auth_client = FakeAuthClient(
            validate_result={"user_id": "u-4", "partner_id": "p-4", "is_active": True},
            roles_result={"hierarchy": 1},
        )
        resolver = ConsolePrincipalResolver(auth_client, local_resolver=local)

        context, principal = await resolver.resolve_request_identity(None, "Bearer revoked.local.jwt", "req-1")

        assert context is None
        assert principal is None
        assert auth_client.validate_calls == []

    async def test_anonymous_when_neither_local_nor_console_recognize_it(self):
        local = FakeLocalResolver(principal=None)
        auth_client = FakeAuthClient(validate_result=None)
        resolver = ConsolePrincipalResolver(auth_client, local_resolver=local)

        context, principal = await resolver.resolve_request_identity(None, "Bearer a.b.c", "req-1")

        assert context is None
        assert principal is None

    async def test_local_store_failure_propagates_not_silently_falls_back(self):
        """A local-DB outage must 500, never silently race to console instead."""
        local = FakeLocalResolver(raise_on_call=ConnectionError("local store unreachable"))
        resolver = ConsolePrincipalResolver(FakeAuthClient(), local_resolver=local)

        with pytest.raises(ConnectionError):
            await resolver.resolve_request_identity("some-cookie", None, "req-1")
