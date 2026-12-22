"""Console-delegated identity resolution (console-core auth/RBAC/wallet
migration — see ``.claude/plans/merry-dancing-giraffe.md``).

``ConsolePrincipalResolver.resolve_request_identity`` matches
``AuthService.resolve_request_identity``'s exact contract — ``(session_token,
authorization, request_id) -> (TenantContext | None, Principal | None)``,
both ``None`` for anonymous callers. ``ConsoleAuthMiddleware`` is the sole
identity middleware as of the Phase D cutover — the ``TenantMiddleware``
alternative it once swapped against (gated by ``CONSOLE_AUTH_ENABLED``) was
removed once this resolver gained the local-fallback below, which made the
split unnecessary.

**Combined local + console resolution (found while scoping the Phase D
cutover — see the plan file's Wave 1/2 sections).**
This resolver was originally bearer-only and ignored ``session_token``
outright, on the assumption that once it became the sole identity
middleware, nothing would need local resolution any more. That assumption
was wrong: ``AuthService.login()``'s console-delegated branch still mints
a local session cookie and a locally-signed JWT (the login/session-minting
redesign that would stop this hasn't landed), and console-core's
``ValidateToken`` has no way to validate either — it only knows tokens it
issued itself. Making this the sole middleware before this was fixed
would have made every session-cookie-authenticated request unresolvable
in production, not just in tests.

So this resolver now tries the injected local ``AuthService`` first
(cheap, no network — and the *only* way a session cookie can ever
resolve, since console-delegated auth has no cookie concept at all),
falling back to console-core only when local resolution doesn't recognize
the credential at all. A bad/expired/unknown credential also collapses to
that same ``None`` from local, so most of the time this is one harmless
wasted round-trip, not a correctness problem — *except* for a JWT-shaped
bearer secret whose signature verifies as unmistakably ours (one of
voiceai's own tokens, just now revoked/disabled/version-stale): that
``None`` is a final verdict, not "unrecognized," so it is never retried
against console-core (``_locally_signed_but_invalid`` below) — otherwise
a console-core outage would turn a clean 401 for, say, a just-logged-out
token into a 500. This covers both directions:
tokens voiceai itself minted (via local login, whether or not that login
delegated to console-core for the password check), and tokens issued
directly by console-core for a caller that never went through voiceai's
own ``/login`` at all (e.g. a partner's API key, or an agent-to-agent
caller). ``local_resolver`` is optional — omitting it (e.g. in a unit test
that only wants to exercise the console path) just means every credential
goes straight to console-core, the original behavior.

Two bearer-credential shapes are resolved via console-core, same dispatch
rule the legacy ``AuthService.authenticate`` already uses: a JWT has two
dots, an opaque API key secret never does.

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


OBOTAAI_AUDIENCE = "obotaai"

class ConsolePrincipalResolver:
    """Resolves credentials via the local AuthService first, console-core's
    AuthService + ApiKeyService second (see the module docstring for why
    both are needed)."""

    def __init__(
        self,
        auth_client: TalkoAuthServiceClient,
        cache: CredentialCacheClient | None = None,
        api_key_client: ApiKeyServiceClient | None = None,
        local_resolver: AuthService | None = None,
        tenant_bridge: bool = False,
    ) -> None:
        self._auth_client = auth_client
        self._cache = cache
        self._api_key_client = api_key_client
        self._local = local_resolver
        self._tenant_bridge = tenant_bridge

    async def resolve_request_identity(
        self, session_token: str | None, authorization: str | None, request_id: str
    ) -> tuple[TenantContext | None, Principal | None]:
        """Resolve one request's credential to its tenant context and principal.

        Tries the local ``AuthService`` first — the only way a session
        cookie can ever resolve, and the common case for a locally-minted
        bearer JWT too — then falls back to console-core for a credential
        local doesn't recognize at all (see module docstring).

        Returns:
            ``(context, principal)`` — both ``None`` for anonymous callers,
            same as the method this replaces.

        Raises:
            Whatever the local store or the underlying gRPC clients raise
            on a transport/server failure — deliberately not absorbed, so
            an outage 500s instead of silently demoting every caller to
            anonymous.
        """
        principal = await self._resolve_caller(session_token, authorization)
        if principal is None:
            return None, None
        context = TenantContext(
            tenant_id=principal.tenant_id,
            request_id=request_id,
            principal_id=principal.user_id,
            scopes=frozenset(principal.effective_scopes()),
        )
        return context, principal

    async def _resolve_caller(self, session_token: str | None, authorization: str | None) -> Principal | None:
        if self._local is not None:
            principal = await self._local.resolve_caller(session_token, authorization)
            if principal is not None:
                return principal
            # A JWT-shaped bearer secret that verifies as unmistakably ours
            # (just revoked/disabled/version-stale now) is a final verdict —
            # never retried against console-core (see module docstring), or
            # a console-core outage would turn a clean 401 for, say, a
            # just-logged-out token into a 500 from the propagated error.
            if await self._local.owns_bearer_jwt_signature(authorization):
                return None
        return await self._resolve_console_caller(authorization)

    async def _resolve_console_caller(self, authorization: str | None) -> Principal | None:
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
        partner_id = payload["partner_id"]
        return Principal(
            user_id=payload["user_id"],
            email=None,
            tenant_id=await self._tenant_for(partner_id),
            role=role,
            auth_type="session",
            partner_id=partner_id,
        )

    async def _tenant_for(self, partner_id: str) -> str:
        """Return the engine tenant for a console partner (spec 0096), or the raw id with the bridge off.

        Engine data is keyed by tenant ObjectId hex, never by partner UUID; the `tenants` row whose slug is the
        partner id is the link, and `AuthService.tenant_for_partner` creates it on first use (a new workspace).
        """
        if not self._tenant_bridge or self._local is None:
            return partner_id
        return await self._local.tenant_for_partner(partner_id)

    async def _api_key_principal(self, secret: str) -> Principal | None:
        if self._api_key_client is None:
            return None
        result = await self._api_key_client.validate_api_key(secret)
        if result is None:
            return None
        # spec-0090: a central key issued for specific products must name this one.
        audiences = result.get("audiences") or []
        if audiences and OBOTAAI_AUDIENCE not in audiences:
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
                "partner_id": principal.partner_id,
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
            partner_id=data.get("partner_id"),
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
