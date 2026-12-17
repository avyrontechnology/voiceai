"""Console partner reads for talko hot-path gates.

Talko owns no partner master: partner existence, liveness and feature
flags come from console-core. All methods fail closed (None / raise)
so callers gate traffic instead of failing open.
"""

from __future__ import annotations

import grpc
from grpc.aio import AioRpcError

from voiceai.grpc_client.console_ids import console_id_str
from voiceai.grpc_client.grpc_client import TalkoGRPCClient
from voiceai.common.logger import get_logger
from voiceai.pub import auth_pb2, auth_pb2_grpc, user_pb2, user_pb2_grpc

logger = get_logger("talko_service_client")


class TalkoAuthServiceClient(TalkoGRPCClient):
    """Console auth client for Talko hot-path gates.

    Talko owns no partner master: partner existence, liveness and feature
    flags come from console-core. All methods fail closed (None / raise)
    so callers gate traffic instead of failing open.
    """

    def __init__(self, server_address: str = ""):
        super().__init__(server_address=server_address)
        self.stub = auth_pb2_grpc.AuthServiceStub(self.channel)
        self.user_stub = user_pb2_grpc.UserServiceStub(self.channel)

    async def validate_token(self, token: str, correlation_id: str = "12345") -> dict | None:
        """Validate a bearer token via console-core gRPC.

        Returns the decoded user payload dict, or None for a bad/expired
        token — console-core's ValidateToken returns ``is_active=False`` as
        a normal response for that (confirmed against its rpc.py: only an
        empty token string raises, and a real server crash raises too), so
        there is no legitimate business-rejection case to special-case
        here. Deliberately no retry/swallow (unlike other methods on this
        client): any AioRpcError is a genuine transport/server failure and
        must propagate so a console-core outage 500s instead of silently
        resolving the caller as anonymous.
        """
        logger.info(f"Sending ValidateToken request for token: {token} correlation_id: {correlation_id}")

        mcontext = auth_pb2.MContext(correlation_id=correlation_id)
        mbody = auth_pb2.MBody(token=token)
        request = auth_pb2.ValidateTokenRequest(mcontext=mcontext, mbody=mbody)
        response = await self.stub.ValidateToken(request)
        logger.info(f"Received response for user: {response.is_active}")
        if not response.is_active:
            return None
        return {
            "is_active": response.is_active,
            "user_session_id": response.session_id,
            "user_id": response.user_id,
            "partner_id": response.partner_id,
        }

    @TalkoGRPCClient.call_with_retry
    async def talko_login(self, credential: str, password: str) -> dict | None:
        """Console partner master row (is_active, status, licenses).

        Returns profile dict on success, None on bad credentials.
        Raises on transport errors (caller decides fallback).
        """
        logger.info(f"Sending TalkoLogin request for credential: {credential}")
        request = auth_pb2.TalkoLoginRequest(credential=credential, password=password)
        try:
            response = await self.stub.TalkoLogin(request)
            logger.info(f"TalkoLogin success for user: {response.user_id}")
            return {
                "user_id": response.user_id,
                "partner_id": response.partner_id,
                "role_id": response.role_id,
                "role_hierarchy": response.role_hierarchy,
                "email": response.email,
                "name": response.name,
                "is_active": response.is_active,
                "is_obotaai_enabled": response.is_obotaai_enabled,
            }
        except AioRpcError as exc:
            if exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                logger.info("TalkoLogin rejected: bad credentials")
                return None
            logger.error(f"gRPC error during TalkoLogin: {exc}")
            raise

    @TalkoGRPCClient.call_with_retry
    async def get_user_child_hierarchy(self, user_ids) -> dict:
        """Fetches child user hierarchies for one or multiple user IDs."""
        user_ids_list = console_id_list(user_ids)
        logger.info(f"Sending GetUserChildHierarchy request for user_ids: {user_ids_list}")

        request = auth_pb2.GetUserChildHierarchyRequest(user_ids=user_ids_list)

        try:
            response = await self.stub.GetUserChildHierarchy(request)
            logger.info(f"Received child hierarchies for user_ids: {user_ids_list}")

            child_hierarchy_dict = {}
            for hierarchy in response.child_hierarchy:
                child_hierarchy_dict[hierarchy.user_id] = {
                    "user_id": hierarchy.user_id,
                    "child_ids": list(hierarchy.child_ids),
                }
            return child_hierarchy_dict
        except AioRpcError as exc:
            logger.error(f"Error during GetUserChildHierarchy call: {exc}")
            return {}

    @TalkoGRPCClient.call_with_retry
    async def get_user_child_details(self, user_id):
        logger.info(f"Sending GetUserChildHierarchy request for user_id: {user_id}")

        request = auth_pb2.GetUserChildDetailsRequest(user_id=console_id_str(user_id))

        try:
            response = await self.stub.GetUserChildDetails(request)
            logger.info(f"Received child user list for user_id: {user_id}: {response.user_detail}")

            child_user_dict = {}
            for user in response.user_detail:
                child_user_dict[user.user_id] = {
                    "user_id": user.user_id,
                    "name": user.name,
                    "is_active": user.is_active,
                    "is_suspended": user.is_suspended,
                }
            return child_user_dict
        except AioRpcError as exc:
            logger.error(f"Error during GetUserChildHierarchy call: {exc}")
            return {}

    @TalkoGRPCClient.call_with_retry
    async def get_user_details(self, user_id):
        logger.info(f"Sending GetUserDetails request for user_id: {user_id}")

        request = auth_pb2.GetUserDetailsRequest(user_id=console_id_str(user_id))

        try:
            response = await self.stub.GetUserDetails(request)
            logger.info(f"Received user details for user_id: {user_id}: {response.user_profile}")
            user = response.user_profile
            user_details = {
                "user_id": user.user_id,
                "name": user.name,
                "email": user.email,
                "partner_id": user.partner_id,
                "role_hierarchy_level": user.role_hierarchy_level,
            }
            return user_details
        except AioRpcError as exc:
            logger.error(f"Error during GetUserDetails call: {exc}")
            return {}

    @TalkoGRPCClient.call_with_retry
    async def get_user_permissions(self, user_id):
        logger.info(f"Sending GetUserPermissions request for user_id: {user_id}")

        request = auth_pb2.GetUserPermissionsRequest(user_id=console_id_str(user_id))

        try:
            response = await self.stub.GetUserPermissions(request)
            logger.info(f"Received permissions for user_id: {user_id}: {response.permissions}")
            return list(response.permissions)
        except AioRpcError as exc:
            logger.error(f"Error during GetUserPermissions call: {exc}")
            return []

    @TalkoGRPCClient.call_with_retry
    async def get_user_roles(self, user_id):
        logger.info(f"Sending GetUserRoles request for user_id: {user_id}")

        request = auth_pb2.GetUserRoleRequest(user_id=console_id_str(user_id))

        try:
            response = await self.stub.GetUserRole(request)
            logger.info(f"Received roles for user_id: {user_id}: {response.role}")
            return {
                "hierarchy": response.hierarchy,
                "roles": response.role,
            }
        except AioRpcError as exc:
            logger.error(f"Error during GetUserRoles call: {exc}")
            return {}

    @TalkoGRPCClient.call_with_retry
    async def get_workspace_users_details(self, user_ids):
        user_ids_list = console_id_list(user_ids)

        logger.info(f"Sending GetUserChildHierarchy request for user_id: {user_ids_list}")

        request = auth_pb2.GetUsersDetailsRequest(user_ids=user_ids_list)

        try:
            response = await self.stub.GetServiceBoardUsersDetails(request)
            logger.info(f"Received child user list for user_ids: {user_ids_list}")

            child_user_dict = {}
            for user in response.user_detail:
                child_user_dict[user.user_id] = {
                    "user_id": user.user_id,
                    "name": user.name,
                    "is_active": user.is_active,
                    "is_suspended": user.is_suspended,
                    "role": getattr(user, "role", None),
                    "role_hierarchy": getattr(user, "role_hierarchy", None),
                    "email": user.email,
                }
            return child_user_dict
        except AioRpcError as exc:
            logger.error(f"Error during GetUserChildHierarchy call: {exc}")
            return {}

    @TalkoGRPCClient.call_with_retry
    async def get_partner_details(self, partner_id) -> dict | None:
        """Console partner master row (is_active, status, licenses)."""
        pid = console_id_str(partner_id)
        logger.info(f"Sending GetPartnerDetails request for partner_id: {pid}")
        request = auth_pb2.GetPartnerDetailsRequest(partner_id=pid)
        try:
            response = await self.stub.GetPartnerDetails(request)
            detail = response.partner_detail
            return {
                "partner_id": detail.partner_id,
                "name": detail.name,
                "is_active": detail.is_active,
                "partner_status": detail.partner_status,
                "active_license": detail.active_license,
            }
        except AioRpcError as exc:
            logger.error(f"Error during GetPartnerDetails call: {exc}")
            if exc.code() == grpc.StatusCode.NOT_FOUND:
                return None
            raise

    @TalkoGRPCClient.call_with_retry
    async def get_partner_meta_data(self, partner_id) -> dict | None:
        """Console partner metadata (feature flags incl. Obota/Talko enablement)."""
        pid = console_id_str(partner_id)
        logger.info(f"Sending GetPartnerMetaDataDetails request for partner_id: {pid}")
        request = auth_pb2.GetPartnerMetaDataDetailsRequest(partner_id=pid)
        try:
            response = await self.stub.GetPartnerMetaDataDetails(request)
            return {
                "is_talko_enabled": response.is_talko_enabled,
                "is_obotaai_enabled": response.is_obotaai_enabled,
                "type_of_business": response.type_of_business,
                "subscription_mode": response.subscription_mode,
            }
        except AioRpcError as exc:
            logger.error(f"Error during GetPartnerMetaDataDetails call: {exc}")
            if exc.code() == grpc.StatusCode.NOT_FOUND:
                return None
            raise

    @TalkoGRPCClient.call_with_retry
    async def list_partners(self, *, is_active_only: bool | None = None) -> list[dict]:
        """Every partner console-core knows about — the Phase 2 backfill's
        starting point for building its email -> partner_id index."""
        logger.info(f"Sending ListPartners request (is_active_only={is_active_only})")
        kwargs = {} if is_active_only is None else {"is_active_only": is_active_only}
        request = auth_pb2.ListPartnersRequest(**kwargs)
        try:
            response = await self.stub.ListPartners(request)
            return [
                {"partner_id": p.partner_id, "name": p.name, "is_active": p.is_active}
                for p in response.partners
            ]
        except AioRpcError as exc:
            logger.error(f"Error during ListPartners call: {exc}")
            return []

    @TalkoGRPCClient.call_with_retry
    async def get_active_users_by_partner_id(self, partner_id) -> list[dict]:
        """Every active user under one partner — the per-partner directory page
        the console-core-identity backfill (Phase 2) uses to build an
        email -> (partner_id, user_id, role_hierarchy) index, since there is
        no bulk email-lookup RPC.
        """
        pid = console_id_str(partner_id)
        logger.info(f"Sending GetActiveUsersByPartnerId request for partner_id: {pid}")
        request = auth_pb2.GetUserDetailsByPartnerIdRequest(partner_id=pid)
        try:
            response = await self.stub.GetActiveUsersByPartnerId(request)
            return [
                {
                    "user_id": u.id,
                    "name": u.name,
                    "email": u.email,
                    "role": u.role,
                    "role_hierarchy": u.role_hierarchy,
                    "role_data_scope": u.role_data_scope,
                }
                for u in response.users
            ]
        except AioRpcError as exc:
            logger.error(f"Error during GetActiveUsersByPartnerId call: {exc}")
            return []

    @TalkoGRPCClient.call_with_retry
    async def get_partner_api_key(self, partner_id):
        logger.info(f"Getting API Key for Partner ID: {partner_id}")

        request = auth_pb2.GetPartnerApiKeyRequest(partner_id=console_id_str(partner_id))

        try:
            response = await self.stub.GetPartnerApiKey(request)
            logger.debug(f"Got the response for Partner API Key: {request}")

            if response.api_key == "None":
                return None
            return response.api_key
        except AioRpcError as exc:
            logger.error(f"Error during GetPartnerApiKey call: {exc}")
            return None

    @TalkoGRPCClient.call_with_retry
    async def get_partner_roles(self, partner_id) -> list[dict]:
        """A partner's real role catalog — used to resolve voiceai's fixed
        4-tier role to a console-core role_id before UpdateUserRole."""
        pid = console_id_str(partner_id)
        logger.info(f"Sending GetPartnerRoles request for partner_id: {pid}")
        request = auth_pb2.GetPartnerRolesRequest(partner_id=pid)
        try:
            response = await self.stub.GetPartnerRoles(request)
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "slug": r.slug,
                    "hierarchy": r.hierarchy,
                    "is_internal": r.is_internal,
                    "is_active": r.is_active,
                    "data_scope": r.data_scope,
                }
                for r in response.roles
            ]
        except AioRpcError as exc:
            logger.error(f"Error during GetPartnerRoles call: {exc}")
            return []

    # -- directory writes (console-core as source of truth) ----------------
    #
    # Deliberately no @call_with_retry on any method below: these are
    # writes (create/update/delete a user, reset a password, mint/redeem
    # an invite), not idempotent reads. The decorator retries blindly on
    # any AioRpcError — including ALREADY_EXISTS/PERMISSION_DENIED, which
    # would just waste two attempts — and swallows the final failure to
    # None, which is indistinguishable from "succeeded with falsy data"
    # for a write. Same reasoning validate_token above already uses: let
    # real errors propagate so the caller decides, instead of silently
    # degrading.

    async def create_user(
        self,
        *,
        name: str,
        email: str,
        phone_number: str,
        password: str,
        partner_id,
        role_id=None,
        parent_id=None,
    ) -> dict:
        """Creates a console-core user. Raises AioRpcError on failure
        (ALREADY_EXISTS if the email/phone is taken, FAILED_PRECONDITION
        for a rejected business rule e.g. duplicate admin for the partner)."""
        logger.info(f"Sending CreateUser request for email: {email}")
        request = auth_pb2.CreateUserRequest(
            name=name,
            email=email,
            phone_number=phone_number,
            password=password,
            partner_id=console_id_str(partner_id),
            role_id=console_id_str(role_id) if role_id else "",
            parent_id=console_id_str(parent_id) if parent_id else "",
        )
        response = await self.stub.CreateUser(request)
        return {
            "user_id": response.user_id,
            "name": response.name,
            "email": response.email,
            "partner_id": response.partner_id,
            "role_id": response.role_id,
        }

    async def reset_password(
        self,
        *,
        acting_user_id,
        email: str,
        new_password: str,
        current_password: str = "",
    ) -> str:
        """Resets a user's password. Raises AioRpcError (PERMISSION_DENIED
        if acting_user_id lacks console:reset_password)."""
        logger.info(f"Sending ResetPassword request for email: {email} (acting user: {acting_user_id})")
        request = auth_pb2.ResetPasswordRpcRequest(
            acting_user_id=console_id_str(acting_user_id),
            email=email,
            current_password=current_password,
            new_password=new_password,
        )
        response = await self.stub.ResetPassword(request)
        return response.message

    async def update_user_role(self, *, acting_user_id, user_id, role_id) -> dict:
        """Changes a user's role. Raises AioRpcError (PERMISSION_DENIED if
        acting_user_id lacks console:update_user, NOT_FOUND if user_id
        doesn't exist)."""
        logger.info(f"Sending UpdateUserRole request for user_id: {user_id} (acting user: {acting_user_id})")
        request = user_pb2.UpdateUserRoleRequest(
            acting_user_id=console_id_str(acting_user_id),
            user_id=console_id_str(user_id),
            role_id=console_id_str(role_id),
        )
        response = await self.user_stub.UpdateUserRole(request)
        return {"user_id": response.user_id, "role_id": response.role_id, "message": response.message}

    async def delete_user(self, *, acting_user_id, user_id) -> str:
        """Soft-deletes a user. Raises AioRpcError (PERMISSION_DENIED if
        acting_user_id lacks console:delete_user, NOT_FOUND if user_id
        doesn't exist)."""
        logger.info(f"Sending DeleteUser request for user_id: {user_id} (acting user: {acting_user_id})")
        request = user_pb2.DeleteUserRequest(
            acting_user_id=console_id_str(acting_user_id),
            user_id=console_id_str(user_id),
        )
        response = await self.user_stub.DeleteUser(request)
        return response.message

    async def create_invite(self, *, acting_user_id, email: str, role_id, name: str | None = None) -> dict:
        """Creates a pending invite. Raises AioRpcError (PERMISSION_DENIED,
        or ALREADY_EXISTS if a pending invite already exists for the
        email)."""
        logger.info(f"Sending CreateInvite request for email: {email} (acting user: {acting_user_id})")
        request = auth_pb2.CreateInviteRequest(
            acting_user_id=console_id_str(acting_user_id),
            email=email,
            name=name or "",
            role_id=console_id_str(role_id),
        )
        response = await self.stub.CreateInvite(request)
        return {
            "invite_id": response.invite_id,
            "email": response.email,
            "token": response.token,
            "expires_at": response.expires_at,
        }

    async def accept_invite(
        self,
        *,
        token: str,
        password: str,
        phone_number: str,
        name: str | None = None,
    ) -> dict:
        """Redeems an invite token, creating the invited user. Raises
        AioRpcError (FAILED_PRECONDITION if the token is invalid, expired,
        or already used)."""
        logger.info("Sending AcceptInvite request")
        request = auth_pb2.AcceptInviteRequest(
            token=token,
            name=name or "",
            password=password,
            phone_number=phone_number,
        )
        response = await self.stub.AcceptInvite(request)
        return {
            "user_id": response.user_id,
            "name": response.name,
            "email": response.email,
            "partner_id": response.partner_id,
            "role_id": response.role_id,
        }

    async def list_invites(self, *, acting_user_id) -> list[dict]:
        """Lists a partner's pending/accepted invites. Raises AioRpcError
        (PERMISSION_DENIED if acting_user_id lacks console:update_user)."""
        logger.info(f"Sending ListInvites request (acting user: {acting_user_id})")
        request = auth_pb2.ListInvitesRequest(acting_user_id=console_id_str(acting_user_id))
        response = await self.stub.ListInvites(request)
        return [
            {
                "id": i.id,
                "email": i.email,
                "name": i.name,
                "role_id": i.role_id,
                "expires_at": i.expires_at,
                "accepted": i.accepted,
            }
            for i in response.invites
        ]

    async def revoke_invite(self, *, acting_user_id, invite_id) -> str:
        """Revokes a pending invite. Raises AioRpcError (PERMISSION_DENIED,
        or NOT_FOUND if invite_id doesn't exist for this partner)."""
        logger.info(f"Sending RevokeInvite request for invite_id: {invite_id} (acting user: {acting_user_id})")
        request = auth_pb2.RevokeInviteRequest(
            acting_user_id=console_id_str(acting_user_id),
            invite_id=console_id_str(invite_id),
        )
        response = await self.stub.RevokeInvite(request)
        return response.message


# Module-level singleton
_talko_auth_service_client: TalkoAuthServiceClient | None = None


def get_talko_auth_service_client() -> TalkoAuthServiceClient:
    """Get or create the TalkoAuthServiceClient singleton."""
    global _talko_auth_service_client
    if _talko_auth_service_client is None:
        _talko_auth_service_client = TalkoAuthServiceClient()
    return _talko_auth_service_client


def reset_talko_auth_service_client() -> None:
    """Drop the cached singleton. Exists for tests: its gRPC channel binds to
    whichever asyncio event loop is running at construction time, and
    pytest-asyncio gives each test function a fresh one — reusing the
    channel across tests raises ``RuntimeError: Event loop is closed``.
    """
    global _talko_auth_service_client
    _talko_auth_service_client = None
