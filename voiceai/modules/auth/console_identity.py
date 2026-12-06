"""Console-delegated identity resolution (Phase 1 of the console-core migration).

``ConsolePrincipalResolver.resolve_request_identity`` matches
``AuthService.resolve_request_identity``'s exact contract — ``(session_token,
authorization, request_id) -> (TenantContext | None, Principal | None)``,
both ``None`` for anonymous callers — so ``ConsoleAuthMiddleware`` can be a
drop-in alternative to ``TenantMiddleware``, selected once at app-build time
by the ``CONSOLE_AUTH_ENABLED`` flag (never both registered at once: this is
a full swap of the identity pipeline, not an overlay).

Only bearer-token (session/JWT-equivalent) resolution is wired here. API-key
bearer secrets are deliberately left unresolved (returns anonymous) — that is
Phase 4's job, once console-core's own scoped-key validation is in place.

Scope/permission resolution stays local-role-derived in this phase:
``Principal.role`` maps console's hierarchy to the existing 4-tier
``UserRole`` via the same ``_console_hierarchy_to_role`` helper the
``TALKO_CENTRAL_LOGIN`` bridge already uses, so ``has_scope``/``has_role``
keep working off voiceai's own ``ROLE_SCOPES`` table exactly as they do
today. Phase 3 replaces that with real console permission-slug checks.
"""

from __future__ import annotations

import json

from voiceai.common.tenancy import TenantContext
from voiceai.core.redis import (
    CredentialCacheClient,
    get_cached_console_principal,
    set_cached_console_principal,
)
from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.service import AuthService

__all__ = ["ConsolePrincipalResolver"]


class ConsolePrincipalResolver:
    """Resolves bearer tokens via console-core's ValidateToken + GetUserRole RPCs."""

    def __init__(
        self,
        auth_client: TalkoAuthServiceClient,
        cache: CredentialCacheClient | None = None,
    ) -> None:
        self._auth_client = auth_client
        self._cache = cache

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
            Whatever ``TalkoAuthServiceClient.validate_token``/
            ``get_user_roles`` raise on a transport/server failure —
            deliberately not absorbed, so a console-core outage 500s
            instead of silently demoting every caller to anonymous.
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

        payload = await self._auth_client.validate_token(secret)
        if payload is None:
            return None

        roles = await self._auth_client.get_user_roles(payload["user_id"])
        role = AuthService._console_hierarchy_to_role(roles.get("hierarchy") if roles else None)

        principal = Principal(
            user_id=payload["user_id"],
            email=None,
            tenant_id=payload["partner_id"],
            role=role,
            auth_type="session",
        )
        await set_cached_console_principal(self._cache, secret, self._principal_to_json(principal))
        return principal

    @staticmethod
    def _principal_to_json(principal: Principal) -> str:
        return json.dumps(
            {
                "user_id": principal.user_id,
                "tenant_id": principal.tenant_id,
                "role": principal.role,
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
            auth_type="session",
        )
