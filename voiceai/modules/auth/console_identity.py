"""Console-delegated identity resolution (console-core auth/RBAC/wallet
migration — see ``.claude/plans/merry-dancing-giraffe.md``).

``ConsolePrincipalResolver.resolve_request_identity`` matches
``AuthService.resolve_request_identity``'s exact contract — ``(session_token,
authorization, request_id) -> (TenantContext | None, Principal | None)``,
both ``None`` for anonymous callers — so ``ConsoleAuthMiddleware`` can be a
drop-in alternative to ``TenantMiddleware``, selected once at app-build time
by the ``CONSOLE_AUTH_ENABLED`` flag (never both registered at once: this is
a full swap of the identity pipeline, not an overlay).

Two bearer-credential shapes are resolved, same dispatch rule the legacy
``AuthService.authenticate`` already uses: a JWT has two dots, an opaque API
key secret never does.

- Session/JWT-equivalent (Phase 1): ``Principal.role`` maps console's
  hierarchy to the existing 4-tier ``UserRole`` via the same
  ``_console_hierarchy_to_role`` helper the ``TALKO_CENTRAL_LOGIN`` bridge
  already uses, so ``has_scope``/``has_role`` keep working off voiceai's own
  ``ROLE_SCOPES`` table exactly as they do today (see Phase 3's resolution
  in the plan: deliberately NOT swapped for console permission-slug checks —
  voiceai's RBAC is too coarse for that mapping to mean anything real yet).
- API key (Phase 4): scopes come back from console-core's ApiKeyService
  verbatim and are used exactly like the legacy key-resolver — literal
  string matching via ``Principal.effective_scopes()``'s key branch, not
  role-derived. This only works because voiceai's own local scope strings
  (``platform:read``, ``platform:write``, ``calls:write``, ``agents:write``,
  ``"*"``) are seeded into console-core's permission catalog as their exact
  literal slugs (console-core's ``permission_mapper.py:OBOTAAI_BRIDGE_SCOPES``) —
  not prefixed like the fine-grained ``obotaai:*`` catalog — specifically so
  they keep matching byte-for-byte.
"""

from __future__ import annotations

import json

from voiceai.common.tenancy import TenantContext
from voiceai.core.redis import (
    CredentialCacheClient,
    get_cached_console_principal,
    set_cached_console_principal,
)
from voiceai.modules.auth.adapters.console_grpc import (
    ApiKeyServiceClient,
    TalkoAuthServiceClient,
)
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.service import AuthService

__all__ = ["ConsolePrincipalResolver"]

#: A JWT has exactly two dots; an opaque API-key secret never does. Same
#: heuristic AuthService.authenticate already uses to pick a verification
#: path without burning a lookup on the wrong one first.
_JWT_DOT_COUNT = 2


class ConsolePrincipalResolver:
    """Resolves bearer credentials via console-core's AuthService + ApiKeyService."""

    def __init__(
        self,
        auth_client: TalkoAuthServiceClient,
        cache: CredentialCacheClient | None = None,
        api_key_client: ApiKeyServiceClient | None = None,
    ) -> None:
        self._auth_client = auth_client
        self._cache = cache
        self._api_key_client = api_key_client

    async def resolve_request_identity(
        self, session_token: str | None, authorization: str | None, request_id: str
    ) -> tuple[TenantContext | None, Principal | None]:
        """Resolve one request's bearer credential to its tenant context and principal.

        ``session_token`` (the legacy session-cookie slot) is accepted for
        signature parity with the method this replaces but is unused —
        console-delegated auth is bearer-token only; there is no
        server-side session store on this side once Phase 7 lands.

        Returns:
            ``(context, principal)`` — both ``None`` for anonymous callers,
            same as the method this replaces.

        Raises:
            Whatever the underlying gRPC clients raise on a transport/server
            failure — deliberately not absorbed, so a console-core outage
            500s instead of silently demoting every caller to anonymous.
        """
        principal = await self._resolve_caller(authorization)
        if principal is None:
            return None, None
        context = TenantContext(
            tenant_id=principal.tenant_id,
            request_id=request_id,
            principal_id=principal.user_id,
            scopes=frozenset(principal.effective_scopes()),
        )
        return context, principal

    async def _resolve_caller(self, authorization: str | None) -> Principal | None:
        if not authorization:
            return None
        scheme, _, secret = authorization.partition(" ")
        if scheme.lower() != "bearer" or not secret.strip():
            return None
        secret = secret.strip()

        cached = await get_cached_console_principal(self._cache, secret)
        if cached is not None:
            return self._principal_from_json(cached)

        is_jwt_shaped = secret.count(".") == _JWT_DOT_COUNT
        principal = (
            await self._session_principal(secret) if is_jwt_shaped else await self._api_key_principal(secret)
        )
        if principal is not None:
            await set_cached_console_principal(self._cache, secret, self._principal_to_json(principal))
        return principal

    async def _session_principal(self, secret: str) -> Principal | None:
        payload = await self._auth_client.validate_token(secret)
        if payload is None:
            return None
        roles = await self._auth_client.get_user_roles(payload["user_id"])
        role = AuthService._console_hierarchy_to_role(roles.get("hierarchy") if roles else None)
        return Principal(
            user_id=payload["user_id"],
            email=None,
            tenant_id=payload["partner_id"],
            role=role,
            auth_type="session",
        )

    async def _api_key_principal(self, secret: str) -> Principal | None:
        if self._api_key_client is None:
            return None
        result = await self._api_key_client.validate_api_key(secret)
        if result is None:
            return None
        user_id = _user_id_from_context(result.get("user_context"))
        return Principal(
            user_id=user_id,
            email=None,
            tenant_id=result["partner_id"],
            role="viewer",  # unused for auth_type="key" — has_scope/has_role read .scopes directly
            auth_type="key",
            scopes=list(result.get("scopes") or []),
            key_id=result.get("id"),
        )

    @staticmethod
    def _principal_to_json(principal: Principal) -> str:
        return json.dumps(
            {
                "user_id": principal.user_id,
                "tenant_id": principal.tenant_id,
                "role": principal.role,
                "auth_type": principal.auth_type,
                "scopes": principal.scopes,
                "key_id": principal.key_id,
            }
        )

    @staticmethod
    def _principal_from_json(raw: str) -> Principal:
        data = json.loads(raw)
        return Principal(
            user_id=data["user_id"],
            email=None,
            tenant_id=data["tenant_id"],
            role=data["role"],
            auth_type=data.get("auth_type", "session"),
            scopes=data.get("scopes") or [],
            key_id=data.get("key_id"),
        )


def _user_id_from_context(user_context: str | None) -> str | None:
    """Best-effort extraction of the generating user's id from an API key's
    ``user_context`` (a JSON string console-core restricts to exactly
    ``{"user_id": <uuid>}`` — see ApiKeyService.__validate_user_context).
    Never raises: an unparseable/empty context just means no user_id,
    matching how legacy keys with no ``created_by`` already behave.
    """
    if not user_context:
        return None
    try:
        data = json.loads(user_context)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    user_id = data.get("user_id")
    return str(user_id) if user_id else None
