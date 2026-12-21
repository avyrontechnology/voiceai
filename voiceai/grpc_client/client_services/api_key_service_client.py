"""gRPC client for console-core's ApiKeyService.

Console-core owns API key issuance/validation centrally. This client lets
voiceai validate a bearer API key (partner_id, scopes, who generated it)
instead of maintaining its own local scoped-ApiKey model.
"""

from __future__ import annotations

import grpc
from grpc.aio import AioRpcError

from voiceai.grpc_client.console_ids import console_id_str
from voiceai.grpc_client.grpc_client import TalkoGRPCClient
from voiceai.common.logger import get_logger
from voiceai.pub import api_key_service_pb2, api_key_service_pb2_grpc

logger = get_logger("api_key_service_client")


class ApiKeyServiceClient(TalkoGRPCClient):
    def __init__(self, server_address: str | None = None):
        super().__init__(server_address)
        self.stub = api_key_service_pb2_grpc.ApiKeyServiceStub(self.channel)

    @TalkoGRPCClient.call_with_retry
    async def validate_api_key(self, key: str) -> dict | None:
        """Returns the key's details if valid+active, else None.

        ``user_context`` is a JSON string (console-core's proto shape);
        callers that need the generating user_id must json.loads it.
        """
        logger.info("Sending ValidateApiKey request")
        request = api_key_service_pb2.ValidateApiKeyRequest(key=key)
        try:
            response = await self.stub.ValidateApiKey(request)
        except AioRpcError as exc:
            if exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                # Invalid/expired key — fail fast, not a transport error to retry.
                return None
            logger.error(f"Error during ValidateApiKey call: {exc}")
            raise
        if not response.is_active:
            return None
        return {
            "id": response.id,
            "partner_id": response.partner_id,
            "is_active": response.is_active,
            "scopes": list(response.scopes),
            "user_context": response.user_context,
            # spec-0090: empty audiences = legacy key valid for any product
            "audiences": list(response.audiences),
            "expires_at": response.expires_at or None,
            "key_prefix": response.key_prefix,
        }

    @TalkoGRPCClient.call_with_retry
    async def mirror_api_key(
        self,
        action: str,
        external_id: str,
        partner_id: str = "",
        name: str = "",
        prefix: str = "",
        scopes: list[str] | None = None,
        expires_at_ms: int = 0,
    ) -> bool:
        """Record (``upsert``) or revoke one engine key in console-core's view-only registry."""
        request = api_key_service_pb2.MirrorApiKeyRequest(
            action=action,
            external_id=external_id,
            partner_id=partner_id,
            name=name,
            prefix=prefix,
            scopes=scopes or [],
            expires_at=expires_at_ms,
        )
        response = await self.stub.MirrorApiKey(request)
        return bool(response.ok)

    @TalkoGRPCClient.call_with_retry
    async def issue_service_key(
        self,
        *,
        issuer_secret: str,
        partner_id: str,
        description: str,
        scopes: list[str],
        audiences: list[str],
        expires_at_ms: int = 0,
    ) -> dict:
        """Ask console-core to mint a central key for ``partner_id``; the raw key is returned once."""
        response = await self.stub.IssueServiceKey(
            api_key_service_pb2.IssueServiceKeyRequest(
                issuer_secret=issuer_secret,
                partner_id=partner_id,
                description=description,
                scopes=scopes,
                audiences=audiences,
                expires_at=expires_at_ms,
            )
        )
        return {"key_id": response.key_id, "key": response.key, "key_prefix": response.key_prefix}

    @TalkoGRPCClient.call_with_retry
    async def revoke_service_key(self, *, issuer_secret: str, partner_id: str, key_id: str) -> bool:
        response = await self.stub.RevokeServiceKey(
            api_key_service_pb2.RevokeServiceKeyRequest(
                issuer_secret=issuer_secret, partner_id=partner_id, key_id=key_id
            )
        )
        return bool(response.revoked)

    @TalkoGRPCClient.call_with_retry
    async def get_api_by_partner_id(self, partner_id) -> dict | None:
        pid = console_id_str(partner_id)
        logger.info(f"Sending GetApiByPartnerId request partner_id={pid}")
        request = api_key_service_pb2.GetApiKeyPartnerIdRequest(partner_id=pid)
        try:
            response = await self.stub.GetApiByPartnerId(request)
            return {
                "id": response.id,
                "key": response.key,
                "description": response.description,
                "is_active": response.is_active,
                "partner_id": response.partner_id,
            }
        except AioRpcError as exc:
            logger.error(f"Error during GetApiByPartnerId call: {exc}")
            return None


_api_key_service_client: ApiKeyServiceClient | None = None


def get_api_key_service_client() -> ApiKeyServiceClient:
    global _api_key_service_client
    if _api_key_service_client is None:
        _api_key_service_client = ApiKeyServiceClient()
    return _api_key_service_client


def reset_api_key_service_client() -> None:
    """Drop the cached singleton. Exists for tests: its gRPC channel binds to
    whichever asyncio event loop is running at construction time, and
    pytest-asyncio gives each test function a fresh one — reusing the
    channel across tests raises ``RuntimeError: Event loop is closed``.
    """
    global _api_key_service_client
    _api_key_service_client = None
