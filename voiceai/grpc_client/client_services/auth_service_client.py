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
from voiceai.pub import auth_pb2, auth_pb2_grpc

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


# Module-level singleton
_talko_auth_service_client: TalkoAuthServiceClient | None = None


def get_talko_auth_service_client() -> TalkoAuthServiceClient:
    """Get or create the TalkoAuthServiceClient singleton."""
    global _talko_auth_service_client
    if _talko_auth_service_client is None:
        _talko_auth_service_client = TalkoAuthServiceClient()
    return _talko_auth_service_client
