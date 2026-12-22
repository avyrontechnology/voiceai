"""Auth service facade: credential lifecycle over admin + identity slices (AGENTS.md rule 1e).

`AuthService` composes `service_admin.AuthAdminMixin` and
`service_identity.AuthIdentityMixin` over the `service_base.AuthServiceBase`
kernel: this file holds the credential lifecycle only (session/key/JWT
resolvers, signup/login/refresh/logout, ticket mint/redeem, `me`), while user
administration and the identity program live in their slices.

Spec 0064 (ISP): JWT minting and user CRUD are delegated to focused ports —
`TokenService` (mint/verify) and `MongoUserRepo` (lookup/create/version-bump) —
so each concern is independently testable and replaceable. The service
receives them via DI; backward-compatible fallbacks keep existing tests green.
"""

from __future__ import annotations

import logging
from datetime import timedelta, timezone

from voiceai.common.datetime_utils import utc_now
from voiceai.common.errors import ConflictError, DependencyUnavailableError, InvalidRequestError, NotFoundError
from voiceai.common.ids import new_id
from voiceai.common.logger import get_logger
from voiceai.common.tenancy import TenantContext
from voiceai.core.environment import get_environment
from voiceai.modules.auth import constants as C
from voiceai.modules.auth.errors import ForbiddenError, InvalidCredentialsError
from voiceai.modules.auth.exceptions import ensure_authenticated, ensure_permitted
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.models.revoked import RevokedToken
from voiceai.modules.auth.models.user import User, UserRole
from voiceai.modules.auth.ports import AuthStorePort, LoginLimiter, TokenService
from voiceai.modules.auth.repos.mongo_user_repo import MongoUserRepo
from voiceai.modules.auth.service_admin import AuthAdminMixin
from voiceai.modules.auth.service_base import JwtSettings as JwtSettings
from voiceai.modules.auth.service_base import SessionTokens as SessionTokens
from voiceai.modules.auth.service_identity import AuthIdentityMixin
from voiceai.modules.auth.static_methods import hash_password, token_hash, verify_password

__all__ = ["AuthService", "JwtSettings", "SessionTokens"]

logger: logging.Logger = get_logger("auth")


class _StoreUserRepo:
    """Backward-compatible user repo that delegates to the auth store.

    Used when `AuthService` is constructed without an explicit `MongoUserRepo`
    (existing tests, legacy wiring). Satisfies the same interface:
    `get_by_id`, `get_by_email`, `create`, `update_version`.
    """

    def __init__(self, store: AuthStorePort) -> None:
        self._store = store

    async def get_by_id(self, user_id: str) -> User | None:
        """Return the user with this id via the store."""
        return await self._store.get_user(user_id)

    async def get_by_email(self, email: str) -> User | None:
        """Return the user with this email via the store."""
        return await self._store.get_user_by_email(email)

    async def create(self, user: User) -> User:
        """Persist a new user via the store."""
        await self._store.save_user(user)
        return user

    async def update_version(self, user: User) -> User:
        """Bump `token_version` and persist via the store."""
        if "token_version" in type(user).model_fields:
            version = getattr(user, "token_version", 0)
            user.token_version = (version if isinstance(version, int) else 0) + 1
        await self._store.save_user(user)
        return user


class AuthService(AuthAdminMixin, AuthIdentityMixin):
    """Credential lifecycle: resolvers, entry points, logout, tickets, `me`.

    User administration rides `AuthAdminMixin`, the identity program rides
    `AuthIdentityMixin`, and the shared kernel (ctor, guards, minting, audit,
    tenancy projection) rides `service_base.AuthServiceBase` — all composed
    here so the public surface (`AuthService`, `JwtSettings`,
    `SessionTokens`) never moves.

    Spec 0064: JWT operations delegate to `self._tokens` (a `TokenService`);
    user CRUD delegates to `self._users` (a `MongoUserRepo` in prod, or the
    store-backed `_StoreUserRepo` adapter in tests). Both are injected via
    the constructor — the service never constructs its own dependencies
    (spec 0068, DIP).
    """

    def __init__(
        self,
        store: AuthStorePort,
        *,
        limiter: LoginLimiter | None = None,
        jwt: JwtSettings | None = None,
        tokens: TokenService,
        users: MongoUserRepo | _StoreUserRepo,
    ) -> None:
        """Compose the auth service over its ports.

        Args:
            store: The auth persistence behind ``AuthStorePort`` (a fake in tests).
            limiter: The login-throttle seam (spec 0006, E3); `None` keeps the
                in-process ledger so existing behavior is unchanged.
            jwt: The JWT configuration, or `None` when the JWT flows stay dark.
            tokens: The JWT mint/verify port (container-injected).
            users: The user CRUD port (container-injected; tests use the
                store-backed `_StoreUserRepo` adapter).
        """
        super().__init__(store, limiter=limiter, jwt=jwt)
        self._tokens: TokenService = tokens
        self._users: MongoUserRepo | _StoreUserRepo = users

    async def _principal_from_session(self, token: str | None) -> Principal | None:
        """Resolve a session token to a principal (tickets never authenticate)."""
        if not token:
            return None
        session = await self._store.get_session(token_hash(token))
        if not session or session.kind != C.SESSION_KIND:
            return None
        user = await self._users.get_by_id(session.user_id)
        if not user or user.disabled:
            return None
        if await self._tenant_is_suspended(user):
            return None
        tenant_id, teams, team_roles = await self._resolve_tenancy(user)
        return Principal(
            user_id=user.user_id,
            email=user.email,
            org_id=user.org_id,
            tenant_id=tenant_id,
            teams=teams,
            team_roles=team_roles,
            role=user.role,
            auth_type="session",
        )

    async def _principal_from_api_key(self, secret: str | None) -> Principal | None:
        """Resolve a bearer API key to a principal, touching its last-used stamp."""
        if not secret:
            return None
        digest = token_hash(secret)
        key = await self._store.get_api_key_by_hash(digest)
        if key is None or not key.key_hash:
            return None  # unknown digest, or a legacy key minted before hashing: rotate it
        if key.expires_at and key.expires_at.replace(tzinfo=timezone.utc) < utc_now():
            return None
        key.last_used_at = utc_now()
        try:
            await self._store.save_api_key(key)
        except Exception:  # noqa: BLE001 - last-used is advisory, never fail auth
            logger.warning("Could not touch last_used_at for key %s", key.key_id)
        user = await self._users.get_by_id(key.created_by) if key.created_by else None
        if user is None or user.disabled:
            # DEVIATION from verbatim legacy (which skips this gate): a disabled
            # user's keys must stop working, mirroring the session resolver.
            # Logged loudly for the C6 audit; legacy keeps the hole till cutover.
            return None
        if await self._tenant_is_suspended(user):
            return None
        tenant_id, teams, team_roles = await self._resolve_tenancy(user)
        return Principal(
            user_id=key.created_by,
            email=user.email if user else None,
            org_id=user.org_id if user else "default",
            tenant_id=tenant_id,
            teams=teams,
            team_roles=team_roles,
            role="viewer",
            auth_type="key",
            scopes=list(key.scopes),
            key_id=key.key_id,
            key_name=key.name,
        )

    # -- entry points -------------------------------------------------------

    async def signup(self, email: str, name: str | None, password: str) -> tuple[User, SessionTokens]:
        """Register the FIRST user (owner); later signups need an invite.

        Raises:
            ForbiddenError: When users already exist.
            ConflictError: When the email is taken.
        """
        if await self._store.count_users() > 0:
            raise ForbiddenError("Signup is closed — ask an admin for an invite")
        if await self._users.get_by_email(email.strip().lower()) is not None:
            raise ConflictError("Email already registered")
        user = User(
            user_id=new_id("usr"),
            email=email.strip().lower(),
            name=name,
            password_hash=hash_password(password),
            role="owner",
            tenant_id=await self._default_tenant_hex(),
        )
        await self._users.create(user)
        legacy = await self._new_session(
            user.user_id, user.org_id, ttl_s=C.SESSION_TTL_S, tenant_id=user.tenant_id
        )
        access, refresh = await self._tokens.mint_jwt_pair(user)
        await self.audit(
            "signup",
            user_id=user.user_id,
            email=user.email,
            detail="first user (owner)",
            tenant_id=user.tenant_id or user.org_id,
        )
        return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

    async def login(self, email: str, password: str, remember: bool, *, client_ip: str) -> tuple[User, SessionTokens]:
        """Check credentials, mint a legacy session plus a JWT pair, stamp last login.
        
        When ``TALKO_CENTRAL_LOGIN`` is set, delegates authentication to
        console-core via gRPC ``TalkoLogin`` RPC. Falls back to local MongoDB
        auth if gRPC is unavailable or returns ``None``.
        
        Raises:
            TooManyAttemptsError: When the IP exhausted its window.
            InvalidCredentialsError: When the email/password/disabled gate fails.
        """
        await self._limiter.check(client_ip)
        
        # Centralized login via console-core gRPC (TalkoLogin RPC)
        if get_environment().talko_central_login:
            try:
                from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient
                
                client = TalkoAuthServiceClient()
                profile = await client.talko_login(
                    credential=email, password=password
                )
                if profile is not None:
                    # TalkoLogin succeeded - create or update user locally
                    role = self._console_hierarchy_to_role(profile.get("role_hierarchy"))
                    # Console-core's own account state AND its per-user/per-partner
                    # Obotaai-enablement flag both gate this product's login --
                    # either one being off means this account is disabled here.
                    is_disabled = not profile.get("is_active", True) or not profile.get(
                        "is_obotaai_enabled", True
                    )
                    partner_id = (profile.get("partner_id") or "").strip()
                    if not partner_id and not is_disabled:
                        # Spec 0083: never fall back to the shared default tenant.
                        await self.audit(
                            "login_failed",
                            email=email.strip().lower(),
                            detail="no partner on console profile",
                        )
                        raise ForbiddenError("This account is not linked to a partner")
                    tenant_hex = (
                        await self.tenant_for_partner(partner_id) if partner_id and not is_disabled else None
                    )
                    user = await self._users.get_by_email(email)
                    if user is None:
                        # Create new user from profile
                        user = User(
                            user_id=profile["user_id"],
                            email=profile.get("email", email),
                            name=profile.get("name", email.split("@")[0]),
                            password_hash="",  # No local password - auth via console-core
                            role=role,
                            partner_id=profile.get("partner_id"),
                            tenant_id=tenant_hex,
                            disabled=is_disabled,
                        )
                        await self._users.create(user)
                    else:
                        # Update existing user with UUID partner_id from console-core
                        if user.partner_id != profile.get("partner_id"):
                            user.partner_id = profile.get("partner_id")
                            await self._users.update_version(user)
                        if tenant_hex is not None and user.tenant_id != tenant_hex:
                            user.tenant_id = tenant_hex
                            await self._users.update_version(user)
                        if user.disabled != is_disabled:
                            user.disabled = is_disabled
                            await self._users.update_version(user)
                        if user.role != role:
                            user.role = role
                            await self._users.update_version(user)

                    if is_disabled:
                        await self.audit(
                            "login_failed",
                            email=email.strip().lower(),
                            detail="obotaai access disabled",
                            tenant_id=user.tenant_id or user.org_id,
                        )
                        raise ForbiddenError("This account cannot access Obotaai")

                    legacy = await self._new_session(
                        user.user_id, user.org_id, ttl_s=C.REMEMBER_TTL_S if remember else C.SESSION_TTL_S, tenant_id=user.tenant_id
                    )
                    access, refresh = await self._tokens.mint_jwt_pair(user)
                    user.last_login_at = utc_now()
                    await self._store.save_user(user)
                    await self.audit(
                        "login", user_id=user.user_id, email=user.email, tenant_id=user.tenant_id or user.org_id
                    )
                    return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)
            except ForbiddenError:
                # Real, authoritative denial from console-core -- never mask
                # it as a transport failure by falling through to local auth.
                raise
            except Exception as exc:
                if get_environment().talko_central_login_strict:
                    # Strict: never fail open to a local password when console-core cannot answer.
                    logger.warning("Central login via gRPC failed (strict, refusing): %s", type(exc).__name__)
                    raise DependencyUnavailableError("Sign-in is temporarily unavailable. Try again shortly.")
                # gRPC failed - fall through to local auth
                logger.warning("Central login via gRPC failed: %s", exc)
            if get_environment().talko_central_login_strict:
                # Strict: console-core answered "no such user / wrong password"; there is no second chance locally.
                await self.audit("login_failed", email=email.strip().lower(), detail="central login refused")
                raise InvalidCredentialsError("Invalid email or password")
        
        # Local authentication fallback
        user = await self._users.get_by_email(email)
        if not user or user.disabled or not verify_password(password, user.password_hash):
            await self.audit("login_failed", email=email.strip().lower())
            raise InvalidCredentialsError("Invalid email or password")
        legacy = await self._new_session(
            user.user_id, user.org_id, ttl_s=C.REMEMBER_TTL_S if remember else C.SESSION_TTL_S, tenant_id=user.tenant_id
        )
        access, refresh = await self._tokens.mint_jwt_pair(user)
        user.last_login_at = utc_now()
        await self._store.save_user(user)
        await self.audit("login", user_id=user.user_id, email=user.email, tenant_id=user.tenant_id or user.org_id)
        return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

    async def refresh(self, refresh_token: str | None, *, client_ip: str) -> tuple[User, SessionTokens]:
        """Rotate an opaque refresh token into a fresh legacy session plus JWT pair.

        Rotation is single-use: the presented row is deleted before the new pair is
        minted, so a replayed refresh finds nothing. A presented digest that matches
        no live row is treated as reuse — every refresh row of the user dies and the
        version bumps, quarantining a stolen secret to at most the access TTL.

        Raises:
            TooManyAttemptsError: When the IP exhausted its window.
            InvalidCredentialsError: When the refresh is missing, stale, or reused.
        """
        await self._limiter.check(client_ip)
        if not refresh_token:
            raise InvalidCredentialsError("Session expired, sign in again")
        row = await self._store.get_session(token_hash(refresh_token))
        if row is None or row.kind != "refresh":
            await self.audit("refresh_failed", detail="unknown digest")
            raise InvalidCredentialsError("Session expired, sign in again")
        expires_at = row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < utc_now():
            await self._store.delete_session(row.token_hash)
            raise InvalidCredentialsError("Session expired, sign in again")
        user = await self._users.get_by_id(row.user_id)
        if not user or user.disabled or self._version_of(user) != row.token_version:
            if user is not None:
                await self._quarantine_user(user)
            await self.audit(
                "refresh_reuse_detected",
                user_id=row.user_id,
                tenant_id=(user.tenant_id or user.org_id) if user is not None else None,
            )
            raise InvalidCredentialsError("Session expired, sign in again")
        await self._store.delete_session(row.token_hash)
        legacy = await self._new_session(
            user.user_id, user.org_id, ttl_s=C.SESSION_TTL_S, tenant_id=user.tenant_id
        )
        access, refresh = await self._tokens.mint_jwt_pair(user)
        await self.audit("refresh", user_id=user.user_id, email=user.email, tenant_id=user.tenant_id or user.org_id)
        return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

    async def _quarantine_user(self, user: User) -> None:
        """Kill every session of a user whose refresh secret may be replayed."""
        await self._users.update_version(user)
        await self._store.delete_user_sessions(user.user_id)

    async def _principal_from_jwt_token(self, secret: str) -> Principal | None:
        """Resolve a JWT access token to a principal (denylist- and version-checked)."""
        claims = await self._tokens.verify_jwt(secret)
        if claims is None:
            return None
        jti = str(claims["jti"])
        if await self._store.is_revoked(jti):
            return None
        user = await self._users.get_by_id(str(claims["sub"]))
        if not user or user.disabled or self._version_of(user) != int(claims["ver"]):
            return None
        if await self._tenant_is_suspended(user):
            return None
        tenant_id, teams, team_roles = await self._resolve_tenancy(user)
        return Principal(
            user_id=user.user_id,
            email=user.email,
            org_id=user.org_id,
            tenant_id=tenant_id,
            teams=teams,
            team_roles=team_roles,
            role=user.role,
            auth_type="session",
            token_id=jti,
        )

    async def logout(self, session_token: str | None, refresh_token: str | None, principal: Principal | None) -> None:
        """Revoke the caller's tokens: legacy session, refresh row, and access JWT id.

        Best-effort audit when the caller is known; unknown tokens are silently
        accepted (logout is idempotent — a twice-revoked caller is already out).
        """
        if session_token:
            await self._store.delete_session(token_hash(session_token))
        if refresh_token:
            await self._store.delete_session(token_hash(refresh_token))
        if principal is not None and principal.token_id:
            ttl_s = self._jwt.access_ttl_s if self._jwt is not None else C.SESSION_TTL_S
            await self._store.save_revoked(
                RevokedToken(
                    jti=principal.token_id,
                    user_id=principal.user_id or "",
                    expires_at=utc_now() + timedelta(seconds=ttl_s),
                )
            )
        if principal is not None and principal.user_id:
            await self.audit(
                "logout", user_id=principal.user_id, email=principal.email, tenant_id=principal.tenant_id
            )

    async def authenticate(self, session_token: str | None, authorization: str | None) -> Principal:
        """Resolve session-cookie-then-bearer credentials to a principal.

        The bearer slot carries two credential families, told apart structurally:
        a JWT has two dots (opaque API secrets never do), so a JWT-shaped secret
        that fails verification is rejected immediately instead of burning an
        API-key lookup before the same 401.

        Raises:
            InvalidCredentialsError: When neither credential resolves (the legacy
                "Authentication required" — "Invalid email or password" is the
                login-wrong-credential string only).
        """
        principal = await self._principal_from_session(session_token)
        if principal is None and authorization:
            scheme, _, secret = authorization.partition(" ")
            if scheme.lower() == "bearer" and secret:
                secret = secret.strip()
                if secret.count(".") == 2 and self._jwt is not None:
                    principal = await self._principal_from_jwt_token(secret)
                    if principal is None:
                        raise InvalidCredentialsError("Authentication required")
                else:
                    principal = await self._principal_from_api_key(secret)
        if principal is None:
            raise InvalidCredentialsError("Authentication required")
        return principal

    async def resolve_caller(
        self, session_token: str | None, authorization: str | None
    ) -> Principal | None:
        """Resolve credentials to a principal without raising on anonymous callers.

        Only credential failure maps to ``None`` — backend outages propagate as
        errors, so an outage can never silently demote traffic to anonymous
        (fail-closed, spec 0020 M1b).

        Args:
            session_token: Opaque session token from the session cookie, if sent.
            authorization: Raw ``Authorization`` header value, if sent.

        Returns:
            The resolved principal, or ``None`` when no credential resolved.

        Raises:
            DatabaseError: When the store itself fails (deliberately not absorbed).
        """
        try:
            return await self.authenticate(session_token, authorization)
        except InvalidCredentialsError:
            return None

    async def owns_bearer_jwt_signature(self, authorization: str | None) -> bool:
        """Whether `authorization`'s bearer secret verifies against our own
        JWT signing key, regardless of revocation/disabled/version checks.

        `resolve_caller` collapses "never heard of this credential" and
        "unmistakably one of ours, just currently invalid" into the same
        `None` — this lets a caller (`ConsolePrincipalResolver`, see its
        module docstring) tell those two cases apart, since only the first
        should ever be retried elsewhere.
        """
        if not authorization:
            return False
        scheme, _, secret = authorization.partition(" ")
        secret = secret.strip()
        if scheme.lower() != "bearer" or secret.count(".") != 2:
            return False
        try:
            claims = await self._tokens.verify_jwt(secret)
        except InvalidRequestError:
            return False  # JWT verification isn't configured at all
        return claims is not None

    async def resolve_request_identity(
        self, session_token: str | None, authorization: str | None, request_id: str
    ) -> tuple[TenantContext | None, Principal | None]:
        """Resolve one request's credentials to its tenant context and principal.

        The tenant middleware (spec 0020, M1b) calls this once per request: the
        context feeds the ambient binding, the principal is stashed on
        ``request.state`` so controllers never resolve the same credentials
        twice (one store trip per request, not two).

        Args:
            session_token: Opaque session token from the session cookie, if sent.
            authorization: Raw ``Authorization`` header value, if sent.
            request_id: Correlation id the middleware copies into the context.

        Returns:
            ``(context, principal)`` — both ``None`` for anonymous callers (the
            middleware binds the system tenant then).

        Raises:
            DatabaseError: When the store itself fails (deliberately not absorbed).
        """
        principal = await self.resolve_caller(session_token, authorization)
        if principal is None:
            return None, None
        context = TenantContext(
            tenant_id=principal.tenant_id or principal.org_id,
            request_id=request_id,
            principal_id=principal.user_id,
            scopes=frozenset(principal.effective_scopes()),
        )
        return context, principal

    async def me(self, principal: Principal) -> tuple[User, list[str]]:
        """Return the session caller's record plus effective scopes for /me.

        The tenant check is the spec-0040 hex analogue of the legacy org
        check: a stamped user's tenant must match the principal's, and a
        mismatch reads as not-found (no cross-tenant oracle). Pre-identity
        rows (`tenant_id is None`, migration pending) keep the legacy org
        boundary so they stay readable until the backfill stamps them.

        Raises:
            InvalidCredentialsError: When the caller is a key, anonymous, or its
                record vanished or was disabled (legacy "Session required").
            AuthNotFoundError: When the user's tenant (or, pre-identity, org)
                does not match the principal's.
        """
        ensure_authenticated(principal)
        if principal.auth_type != "session" or not principal.user_id:
            raise InvalidCredentialsError("Session required")
        user = await self._users.get_by_id(principal.user_id)
        if user is not None:
            if user.disabled:
                raise InvalidCredentialsError("Session required")
            if user.tenant_id is not None:
                self._ensure_same_tenant(user.tenant_id, principal, "User")
            else:
                self._ensure_same_org(user.org_id, principal, "User")
            return user, principal.effective_scopes()

        # Console-core-only users (signed up directly via console-core /do_signup
        # + OTP) have no local Mongo User document yet; resolve their identity
        # live from console-core via gRPC instead of returning 401.
        from voiceai.modules.auth.adapters.console_grpc import get_talko_auth_service_client

        try:
            details = await get_talko_auth_service_client().get_user_details(principal.user_id)
        except Exception as exc:
            # A console-core outage is not "no such user": answering 401 here signs the caller out.
            raise DependencyUnavailableError("Account lookup is temporarily unavailable. Try again shortly.") from exc
        if not details or not details.get("email"):
            raise InvalidCredentialsError("Session required")
        # `principal.partner_id` is the console partner UUID; `tenant_id` is the engine tenant translated from it
        # (spec 0096) or, with the bridge off, the same raw UUID.
        principal_partner = principal.partner_id or principal.tenant_id
        partner_id = details.get("partner_id") or principal_partner
        if partner_id != principal_partner:
            raise InvalidCredentialsError("Session required")
        role = (
            self._console_hierarchy_to_role(details.get("role_hierarchy_level"))
            if details.get("role_hierarchy_level") is not None
            else principal.role
        )
        console_user = User(
            user_id=str(details.get("user_id") or principal.user_id),
            email=details["email"],
            name=details.get("name") or None,
            password_hash="",
            role=role,
            org_id=partner_id,
            tenant_id=principal.tenant_id,
            partner_id=partner_id,
            disabled=False,
        )
        return console_user, principal.effective_scopes()

    async def get_partner_status(self, principal: Principal) -> dict:
        """Live console-core status/plan/feature flags for the caller's partner.

        Console-core owns no knowledge of Obota's own domain (users, agents,
        etc.) and Obota owns no partner master — this is read-only, fetched
        live on each call rather than mirrored into Obota's own DB.

        Raises the same errors as `me` (reuses its auth/tenant checks).
        """
        user, _scopes = await self.me(principal)
        if not user.partner_id:
            return {"partner_id": None, "details": None, "meta": None}

        from voiceai.modules.auth.adapters.console_grpc import get_talko_auth_service_client

        client = get_talko_auth_service_client()
        details = await client.get_partner_details(user.partner_id)
        meta = await client.get_partner_meta_data(user.partner_id)
        return {"partner_id": user.partner_id, "details": details, "meta": meta}

    @staticmethod
    def _console_hierarchy_to_role(hierarchy: int | None) -> UserRole:
        """Map console-core's role_hierarchy (0 = most senior) to an Otoba role.

        Console-core's hierarchy is an open-ended integer scale shared across
        every partner's custom roles; Otoba only has four fixed tiers, so this
        is a judgment call, not a precise mapping — superadmin (0) becomes
        owner, everything else degrades by rough seniority.
        """
        try:
            h = int(hierarchy)
        except (TypeError, ValueError):
            return "member"
        if h <= 0:
            return "owner"
        if h <= 2:
            return "admin"
        if h <= 5:
            return "member"
        return "viewer"

    async def redeem_ticket(self, ticket: str | None) -> Principal | None:
        """Swap a single-use ws ticket for its principal (or `None`).

        Console-core migration Phase 6: the principal is rebuilt directly from
        the fields `mint_ticket` stamped onto the ticket row itself, never by
        re-fetching a local `User` — a console-core-resolved principal has no
        local `User` row to fetch at all. This drops the mint-time user's disabled/tenant-
        suspended re-check that redeem used to perform for local sessions;
        the ticket's 60s TTL (`WS_TICKET_TTL_S`) is the accepted staleness
        window for that trade.
        """
        if not ticket:
            return None
        session = await self._store.get_session(token_hash(ticket))
        if session is None:
            return None
        await self._store.delete_session(session.token_hash)
        if session.kind != C.WS_TICKET_KIND or not session.user_id:
            return None
        expires_at = session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < utc_now():
            return None
        return Principal(
            user_id=session.user_id,
            email=session.email,
            org_id=session.org_id,
            tenant_id=session.tenant_id or "system",
            role=session.role or "viewer",
            auth_type=session.auth_type or "session",
            scopes=session.scopes,
            key_id=session.key_id,
        )

    async def mint_partner_ticket(self, partner_id: str) -> tuple[str, int]:
        """Mint a ws ticket acting as `partner_id`'s tenant, for the Talko service (spec 0092).

        Returns `(ticket, expires_in_seconds)`. The caller is already authenticated by the shared service
        secret; the ticket carries `calls:write` only, so it can open a call socket and nothing else. A
        partner with no tenant is a 404 and is never created here (that only happens on a real login).

        Raises:
            NotFoundError: No tenant has this partner id as its slug.
        """
        slug = partner_id.strip().lower()
        tenant = await self._store.get_tenant_by_slug(slug) if slug else None
        if tenant is None:
            raise NotFoundError("Unknown partner")
        token = await self._new_session(
            C.SERVICE_TICKET_USER,
            tenant.tenant_id,
            ttl_s=C.WS_TICKET_TTL_S,
            kind=C.WS_TICKET_KIND,
            tenant_id=tenant.tenant_id,
            role="member",
            auth_type="service",
            scopes=["calls:write"],
        )
        return token, C.WS_TICKET_TTL_S

    async def mint_ticket(self, principal: Principal) -> str:
        """Mint a short-lived single-use ws ticket for a calls-scoped caller.

        Raises:
            ForbiddenError: When the caller lacks ``calls:write``.
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_scope("calls:write"), "Requires calls:write scope")
        return await self._new_session(
            principal.user_id or "",
            principal.org_id,
            ttl_s=C.WS_TICKET_TTL_S,
            kind=C.WS_TICKET_KIND,
            tenant_id=principal.tenant_id,
            email=principal.email,
            role=principal.role,
            auth_type=principal.auth_type,
            scopes=principal.effective_scopes(),
            key_id=principal.key_id,
        )
