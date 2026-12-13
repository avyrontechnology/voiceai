"""Auth user administration slice: invites, users, password, audit reads (spec 0040).

`AuthAdminMixin` owns the directory-administration use cases: invite issue /
redeem / listing / revocation, user listing, role changes, deletion, password
rotation, and tenant-scoped audit reads. It inherits the shared kernel
(`service_base.AuthServiceBase`) for minting, guards, and audit writes, and
composes into `service.AuthService` — one responsibility per file. Split cited
by spec 0040 (integrator): the identity program grew `service.py` past the
800-line canonical budget.
"""

from __future__ import annotations

import logging
from datetime import timedelta, timezone

import grpc
from grpc.aio import AioRpcError

from voiceai.common.datetime_utils import utc_now
from voiceai.common.errors import ConflictError, InvalidRequestError
from voiceai.common.ids import new_id
from voiceai.common.logger import get_logger
from voiceai.core.environment import get_environment
from voiceai.modules.auth import constants as C
from voiceai.modules.auth.errors import (
    AuthNotFoundError,
    ForbiddenError,
    InvalidCredentialsError,
    InviteInvalidError,
)
from voiceai.modules.auth.exceptions import (
    ensure_authenticated,
    ensure_found,
    ensure_invite_valid,
    ensure_permitted,
)
from voiceai.modules.auth.models.audit import AuthEvent
from voiceai.modules.auth.models.invite import Invite
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.models.user import User, UserRole
from voiceai.modules.auth.service_base import AuthServiceBase, SessionTokens
from voiceai.modules.auth.static_methods import hash_password, new_token, token_hash, verify_password

__all__ = ["AuthAdminMixin"]

logger: logging.Logger = get_logger("auth")

#: Marks a locally-saved Invite row as a shadow copy of a console-core
#: invite (listing/audit visibility only) — never a real redeemable
#: token_hash, so a local accept_invite lookup can never match it.
_CONSOLE_INVITE_MARKER = "console-delegated:"


class AuthAdminMixin(AuthServiceBase):
    """Directory administration over the shared kernel (mixed into `AuthService`)."""

    # -- invites ------------------------------------------------------------

    async def _resolve_console_role_id(self, partner_id: str, role: UserRole, client) -> str:
        """Best-effort map of voiceai's 4-tier role to one of partner_id's
        own console-core role rows, by matching the bands
        `_console_hierarchy_to_role` already uses (the same lossy mapping
        login()'s shadow-write relies on, just inverted). Raises
        InvalidRequestError if the partner's catalog has no active role in
        that band — delegation can't guess at a role_id, so it fails closed
        instead of picking one arbitrarily.
        """
        roles = await client.get_partner_roles(partner_id)
        candidates = [
            r for r in roles if r["is_active"] and self._console_hierarchy_to_role(r["hierarchy"]) == role
        ]
        if not candidates:
            raise InvalidRequestError(
                f"Partner's console-core role catalog has no active role mapping to '{role}' — "
                "cannot delegate this role change"
            )
        candidates.sort(key=lambda r: r["hierarchy"])
        return candidates[0]["id"]

    async def invite(self, principal: Principal, email: str, name: str | None, role: UserRole) -> tuple[Invite, str]:
        """Create an invite; HYBRID delivery — the raw token returns to the caller.

        When ``TALKO_CENTRAL_LOGIN`` is set and the inviting admin already
        has a console-core identity (``partner_id`` set), delegates to
        console-core's ``CreateInvite`` RPC — the real, redeemable token
        then lives only there. A local shadow `Invite` row (dummy
        token_hash, never matchable by accept_invite) is still saved so
        `list_invites` keeps working unchanged. Unlike `login()`, this does
        NOT fall back to local-only on a console-core failure: a half-issued
        invite that silently became local-only would be confusing and
        couldn't be revoked from console-core later, so the error propagates
        instead (fail closed on this write).

        Raises:
            ForbiddenError: When the caller is not an admin, or grants
                owner/admin without being owner.
            ConflictError: When the email is already registered.
            InvalidRequestError: When delegated and the partner's
                console-core role catalog has no role matching `role`.
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_role("admin"), "Requires admin role or higher")
        if role in ("owner", "admin") and principal.role != "owner":
            raise ForbiddenError("Only owners can invite owners or admins")
        if await self._store.get_user_by_email(email.strip().lower()) is not None:
            raise ConflictError("Email already registered")

        normalized_email = email.strip().lower()

        if get_environment().talko_central_login:
            inviter = await self._store.get_user(principal.user_id)
            if inviter is not None and inviter.partner_id:
                from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient

                client = TalkoAuthServiceClient()
                try:
                    role_id = await self._resolve_console_role_id(inviter.partner_id, role, client)
                    result = await client.create_invite(
                        acting_user_id=inviter.user_id, email=normalized_email, role_id=role_id, name=name
                    )
                except AioRpcError as exc:
                    logger.error("Console-core CreateInvite failed for %s: %s", normalized_email, exc)
                    if exc.code() == grpc.StatusCode.ALREADY_EXISTS:
                        raise ConflictError("An active invite already exists for this email") from exc
                    if exc.code() == grpc.StatusCode.PERMISSION_DENIED:
                        raise ForbiddenError("Not permitted to invite users in console-core") from exc
                    raise InvalidRequestError("Could not create invite in console-core") from exc

                shadow = Invite(
                    invite_id=new_id("inv"),
                    email=normalized_email,
                    name=name,
                    role=role,
                    org_id=principal.org_id,
                    tenant_id=principal.tenant_id,
                    token_hash=_CONSOLE_INVITE_MARKER + result["invite_id"],
                    expires_at=utc_now() + timedelta(seconds=C.INVITE_TTL_S),
                    created_by=principal.user_id,
                )
                await self._store.save_invite(shadow)
                await self.audit(
                    "invite", user_id=principal.user_id, email=principal.email, detail=f"{normalized_email} as {role}"
                )
                return shadow, result["token"]

        token = new_token()
        invite = Invite(
            invite_id=new_id("inv"),
            email=normalized_email,
            name=name,
            role=role,
            org_id=principal.org_id,
            tenant_id=principal.tenant_id,
            token_hash=token_hash(token),
            expires_at=utc_now() + timedelta(seconds=C.INVITE_TTL_S),
            created_by=principal.user_id,
        )
        await self._store.save_invite(invite)
        await self.audit(
            "invite",
            user_id=principal.user_id,
            email=principal.email,
            detail=f"{invite.email} as {invite.role}",
        )
        return invite, token

    async def accept_invite(
        self, token: str, name: str | None, password: str, phone_number: str | None = None
    ) -> tuple[User, SessionTokens]:
        """Redeem an invite token into a user plus a first legacy session and JWT pair.

        Tries the local invite store first (so invites issued before
        delegation was turned on, or while it was off, stay redeemable).
        If no local match and ``TALKO_CENTRAL_LOGIN`` is set, tries
        console-core's ``AcceptInvite`` RPC instead — this is where a
        console-delegated invite's real token actually lives. No fallback
        the other way: a remote attempt that fails stays failed (fail
        closed), it does not retry against the local store.

        Raises:
            InviteInvalidError: When no live invite matches the token
                locally or in console-core.
            InvalidRequestError: When delegated and no phone_number was
                supplied (console-core's user record requires one).
            ConflictError: When the invite email registered meanwhile.
        """
        digest = token_hash(token)
        raw_match = await self._store.get_invite_by_token_hash(digest)
        matched = None if (raw_match is not None and raw_match.accepted) else raw_match

        # Only genuinely new to this store (no row at all, not even an
        # already-accepted/expired one) is worth trying console-core for —
        # a local invite that exists but is used/expired stays a definite
        # local rejection (InviteInvalidError below), never a remote retry.
        if raw_match is None and get_environment().talko_central_login:
            if not phone_number:
                raise InvalidRequestError("A phone number is required to accept this invite")
            from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient

            client = TalkoAuthServiceClient()
            try:
                profile = await client.accept_invite(
                    token=token, name=name, password=password, phone_number=phone_number
                )
            except AioRpcError as exc:
                logger.error("Console-core AcceptInvite failed: %s", exc)
                if exc.code() == grpc.StatusCode.ALREADY_EXISTS:
                    raise ConflictError("Email already registered") from exc
                raise InviteInvalidError("Invite invalid or expired") from exc

            partner_roles = await client.get_partner_roles(profile["partner_id"])
            matching = [r for r in partner_roles if r["id"] == profile["role_id"]]
            role: UserRole = self._console_hierarchy_to_role(matching[0]["hierarchy"] if matching else None)

            user = User(
                user_id=profile["user_id"],
                email=profile["email"],
                name=profile.get("name") or (name or profile["email"].split("@")[0]),
                password_hash="",  # No local password - auth via console-core
                role=role,
                partner_id=profile["partner_id"],
            )
            await self._store.save_user(user)
            legacy = await self._new_session(
                user.user_id, user.org_id, ttl_s=C.SESSION_TTL_S, tenant_id=user.tenant_id
            )
            access, refresh = await self._new_jwt_pair(user)
            await self.audit("invite_accepted", user_id=user.user_id, email=user.email, detail=f"as {user.role}")
            return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

        live: Invite = ensure_invite_valid(matched)
        expires_at = live.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < utc_now():
            raise InviteInvalidError("Invite invalid or expired")
        if await self._store.get_user_by_email(live.email) is not None:
            raise ConflictError("Email already registered")
        user = User(
            user_id=new_id("usr"),
            email=live.email,
            name=name or live.name,
            password_hash=hash_password(password),
            role=live.role,
            org_id=live.org_id,
            tenant_id=live.tenant_id,
        )
        await self._store.save_user(user)
        live.accepted = True
        await self._store.save_invite(live)
        # Spec 0041 integrator: claim pre-accept team grants. The UI grants by
        # invite email (no user row exists yet), so membership rows keyed by
        # email wait here; re-key them to the minted user_id so they resolve
        # instead of orphaning. Email-keyed rows never match a real user id
        # (`usr_` prefix), so the rewrite is collision-free by construction.
        # Legacy stores predate the identity tail (getattr guard, T7 retires
        # them); the module Fake/Mongo stores always carry it.
        list_memberships = getattr(self._store, "list_memberships", None)
        if list_memberships is not None:
            for pending in await list_memberships(live.email):
                pending.user_id = user.user_id
                await self._store.save_membership(pending)
        legacy = await self._new_session(
            user.user_id, user.org_id, ttl_s=C.SESSION_TTL_S, tenant_id=user.tenant_id
        )
        access, refresh = await self._new_jwt_pair(user)
        await self.audit("invite_accepted", user_id=user.user_id, email=user.email, detail=f"as {user.role}")
        return user, SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

    async def list_invites(self, principal: Principal) -> list[Invite]:
        """Return pending invites, token hashes never leaving the store (admins only).

        Raises:
            ForbiddenError: When the caller is not an admin.
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_role("admin"), "Requires admin role or higher")
        return [i for i in await self._store.list_invites() if not i.accepted and i.org_id == principal.org_id]

    async def delete_invite(self, principal: Principal, invite_id: str) -> None:
        """Revoke an invite (admins only).

        Raises:
            ForbiddenError: When the caller is not an admin.
            AuthNotFoundError: When the invite does not exist or belongs to
                another org (no cross-tenant oracle).
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_role("admin"), "Requires admin role or higher")
        invite: Invite = ensure_found(await self._store.get_invite(invite_id), "Invite not found")
        self._ensure_same_org(invite.org_id, principal, "Invite")
        await self._store.delete_invite(invite_id)
        await self.audit("invite_revoked", user_id=principal.user_id, email=principal.email, detail=invite_id)

    # -- admin --------------------------------------------------------------

    async def list_users(self, principal: Principal) -> list[User]:
        """Return every user in the caller's org (admins only).

        Raises:
            ForbiddenError: When the caller is not an admin.
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_role("admin"), "Requires admin role or higher")
        return [u for u in await self._store.list_users() if u.org_id == principal.org_id]

    async def _assert_last_owner_safe(self, target: User) -> None:
        """Reject de-powering the target org's last active owner (shared by role/delete)."""
        if target.role != "owner" or target.disabled:
            return
        owners = [
            u
            for u in await self._store.list_users()
            if u.role == "owner" and not u.disabled and u.org_id == target.org_id
        ]
        if len(owners) <= 1:
            raise InvalidRequestError("Cannot remove the last active owner")

    async def set_user_role(self, principal: Principal, target_id: str, role: UserRole) -> User:
        """Change a user's role, revoking their sessions and access tokens (owners only).

        When ``TALKO_CENTRAL_LOGIN`` is set and BOTH the acting owner and
        the target already have a console-core identity (``partner_id``
        set on both), delegates to console-core's ``UpdateUserRole`` RPC
        first; the local row is only updated after that call succeeds, so
        the two stores never drift with console-core behind. If either
        side lacks a console-core identity (not yet matched/backfilled),
        this runs entirely locally, unchanged.

        Raises:
            ForbiddenError: When the caller is not an owner, or (when
                delegated) console-core rejects the caller's permission.
            AuthNotFoundError: When the target does not exist or belongs to
                another org (no cross-tenant oracle).
            InvalidRequestError: On self-edit, last-owner removal, or (when
                delegated) console-core has no role matching `role` for
                this partner.
        """
        actor = await self._require_owner(principal)
        target: User = ensure_found(await self._store.get_user(target_id), "User not found")
        self._ensure_same_org(target.org_id, principal, "User")
        if target.user_id == actor.user_id:
            raise InvalidRequestError("Cannot change your own role")
        await self._assert_last_owner_safe(target)

        if get_environment().talko_central_login:
            actor_user = await self._store.get_user(actor.user_id)
            if actor_user is not None and actor_user.partner_id and target.partner_id:
                from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient

                client = TalkoAuthServiceClient()
                try:
                    role_id = await self._resolve_console_role_id(target.partner_id, role, client)
                    await client.update_user_role(
                        acting_user_id=actor_user.user_id, user_id=target.user_id, role_id=role_id
                    )
                except AioRpcError as exc:
                    logger.error("Console-core UpdateUserRole failed for user %s: %s", target.user_id, exc)
                    if exc.code() == grpc.StatusCode.PERMISSION_DENIED:
                        raise ForbiddenError("Not permitted to change this user's role in console-core") from exc
                    if exc.code() == grpc.StatusCode.NOT_FOUND:
                        raise AuthNotFoundError("User not found in console-core") from exc
                    raise InvalidRequestError("Could not update role in console-core") from exc

        target.role = role
        await self._bump_version(target)
        await self._store.save_user(target)
        await self._store.delete_user_sessions(target_id)
        await self.audit(
            "role_change",
            user_id=actor.user_id,
            email=actor.email,
            detail=f"{target.email} -> {role}",
        )
        return target

    async def delete_user(self, principal: Principal, target_id: str) -> None:
        """Delete a user plus all their sessions (owners only).

        When ``TALKO_CENTRAL_LOGIN`` is set and BOTH the acting owner and
        the target already have a console-core identity, delegates to
        console-core's ``DeleteUser`` RPC (soft-delete there too) before
        touching the local row — fail closed, no local-only fallback on a
        console-core error.

        Raises:
            ForbiddenError: When the caller is not an owner, or (when
                delegated) console-core rejects the caller's permission.
            AuthNotFoundError: When the target does not exist or belongs to
                another org (no cross-tenant oracle).
            InvalidRequestError: On self-delete or last-owner removal.
        """
        actor = await self._require_owner(principal)
        target: User = ensure_found(await self._store.get_user(target_id), "User not found")
        self._ensure_same_org(target.org_id, principal, "User")
        if target.user_id == actor.user_id:
            raise InvalidRequestError("Cannot delete yourself")
        await self._assert_last_owner_safe(target)

        if get_environment().talko_central_login:
            actor_user = await self._store.get_user(actor.user_id)
            if actor_user is not None and actor_user.partner_id and target.partner_id:
                from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient

                client = TalkoAuthServiceClient()
                try:
                    await client.delete_user(acting_user_id=actor_user.user_id, user_id=target.user_id)
                except AioRpcError as exc:
                    logger.error("Console-core DeleteUser failed for user %s: %s", target.user_id, exc)
                    if exc.code() == grpc.StatusCode.PERMISSION_DENIED:
                        raise ForbiddenError("Not permitted to delete this user in console-core") from exc
                    if exc.code() == grpc.StatusCode.NOT_FOUND:
                        raise AuthNotFoundError("User not found in console-core") from exc
                    raise InvalidRequestError("Could not delete user in console-core") from exc

        await self._store.delete_user_sessions(target_id)
        await self._store.delete_user(target_id)
        await self.audit("user_deleted", user_id=actor.user_id, email=actor.email, detail=target.email)

    async def change_password(
        self,
        principal: Principal,
        current_password: str,
        new_password: str,
    ) -> SessionTokens:
        """Rotate a session caller's password, re-issuing their tokens.

        Unlike the legacy keep-current-session sweep, rotation always re-issues:
        the version bump kills every outstanding access token (including the
        caller's, within its short TTL) and every session row dies, so the caller
        leaves with the only live pair. Strictly stronger, and the only sound
        story once access tokens are stateless.

        When ``TALKO_CENTRAL_LOGIN`` is set and the caller already has a
        console-core identity, delegates to console-core's
        ``ResetPassword`` RPC (which verifies `current_password` itself)
        instead of checking a local hash — console-delegated users are
        created with an empty local hash (see `login()`), so a local check
        would always fail for them. Fails closed: a console-core rejection
        is surfaced as-is, never silently retried against the (absent)
        local password.

        Raises:
            ForbiddenError: When the caller has no login session.
            InvalidCredentialsError: When the record vanished or the current
                password mismatches (one gate — no user enumeration).
            InvalidRequestError: When delegated and console-core rejects
                the change for a reason other than a bad current password.
        """
        ensure_authenticated(principal)
        if principal.auth_type != "session" or not principal.user_id:
            raise ForbiddenError("Password change requires a login session")
        user = await self._store.get_user(principal.user_id)
        if not user:
            raise InvalidCredentialsError("Current password is incorrect")

        if get_environment().talko_central_login and user.partner_id:
            from voiceai.modules.auth.adapters.console_grpc import TalkoAuthServiceClient

            client = TalkoAuthServiceClient()
            try:
                await client.reset_password(
                    acting_user_id=user.user_id,
                    email=user.email,
                    current_password=current_password,
                    new_password=new_password,
                )
            except AioRpcError as exc:
                logger.error("Console-core ResetPassword failed for user %s: %s", user.user_id, exc)
                if exc.code() in (grpc.StatusCode.FAILED_PRECONDITION, grpc.StatusCode.PERMISSION_DENIED):
                    raise InvalidCredentialsError("Current password is incorrect") from exc
                raise InvalidRequestError("Could not change password in console-core") from exc
        else:
            if not verify_password(current_password, user.password_hash):
                raise InvalidCredentialsError("Current password is incorrect")
            user.password_hash = hash_password(new_password)

        await self._bump_version(user)
        await self._store.save_user(user)
        await self._store.delete_user_sessions(user.user_id)
        legacy = await self._new_session(
            user.user_id, user.org_id, ttl_s=C.SESSION_TTL_S, tenant_id=user.tenant_id
        )
        access, refresh = await self._new_jwt_pair(user)
        await self.audit("password_change", user_id=user.user_id, email=user.email)
        return SessionTokens(legacy_token=legacy, access_token=access, refresh_token=refresh)

    async def auth_events(self, principal: Principal) -> list[AuthEvent]:
        """Return recent audit events in the caller's tenant, newest first (admins only).

        Raises:
            ForbiddenError: When the caller is not an admin.
        """
        ensure_authenticated(principal)
        ensure_permitted(principal.has_role("admin"), "Requires admin role or higher")
        return [e for e in await self._store.list_auth_events() if e.tenant_id == principal.tenant_id]
