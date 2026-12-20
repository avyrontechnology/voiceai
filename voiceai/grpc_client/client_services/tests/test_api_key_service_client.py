"""ApiKeyServiceClient tests: real in-process gRPC server + real client.

Fake servicer implements ApiKeyService with console-core's field numbers
(same .proto, independently vendored into both repos); the client parses
them. Matches console-core's real rpc.py behavior: an invalid key raises
UNAUTHENTICATED, not a normal is_active=False response.
"""

import grpc
import pytest
import pytest_asyncio

from voiceai.grpc_client.client_services.api_key_service_client import (
    ApiKeyServiceClient,
)
from voiceai.pub import api_key_service_pb2
from voiceai.pub.api_key_service_pb2_grpc import (
    ApiKeyServiceServicer,
    add_ApiKeyServiceServicer_to_server,
)


class FakeApiKeyService(ApiKeyServiceServicer):
    async def ValidateApiKey(self, request, context):
        if request.key == "bad-key":
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid or expired API key.")
        return api_key_service_pb2.ValidateApiKeyResponse(
            id="key-1",
            key=request.key,
            partner_id="p-1",
            is_active=True,
            scopes=["talko:get_leads", "obotaai:create_agent"],
            user_context='{"user_id": "u-1"}',
        )

    async def GetApiByPartnerId(self, request, context):
        if request.partner_id == "no-key":
            await context.abort(grpc.StatusCode.NOT_FOUND, "No active API key found.")
        return api_key_service_pb2.PartnerApiKeyResponse(
            id="key-1",
            key="the-key-value",
            description="Partner key",
            is_active=True,
            partner_id=request.partner_id,
        )


@pytest_asyncio.fixture
async def api_key_client():
    server = grpc.aio.server()
    add_ApiKeyServiceServicer_to_server(FakeApiKeyService(), server)
    port = server.add_insecure_port("localhost:0")
    await server.start()
    client = ApiKeyServiceClient(server_address=f"localhost:{port}")
    yield client
    await client.close_channel()
    await server.stop(grace=0)


class TestValidateApiKey:
    @pytest.mark.asyncio
    async def test_returns_parsed_key_details(self, api_key_client):
        result = await api_key_client.validate_api_key("good-key")
        assert result == {
            "id": "key-1",
            "partner_id": "p-1",
            "is_active": True,
            "scopes": ["talko:get_leads", "obotaai:create_agent"],
            "user_context": '{"user_id": "u-1"}',
            # spec-0090 additions: a legacy key has no audiences, expiry or prefix
            "audiences": [],
            "expires_at": None,
            "key_prefix": "",
        }

    @pytest.mark.asyncio
    async def test_invalid_key_fails_closed_to_none(self, api_key_client):
        result = await api_key_client.validate_api_key("bad-key")
        assert result is None


class TestGetApiByPartnerId:
    @pytest.mark.asyncio
    async def test_returns_parsed_key(self, api_key_client):
        result = await api_key_client.get_api_by_partner_id("p-1")
        assert result == {
            "id": "key-1",
            "key": "the-key-value",
            "description": "Partner key",
            "is_active": True,
            "partner_id": "p-1",
        }

    @pytest.mark.asyncio
    async def test_no_key_fails_closed_to_none(self, api_key_client):
        result = await api_key_client.get_api_by_partner_id("no-key")
        assert result is None
