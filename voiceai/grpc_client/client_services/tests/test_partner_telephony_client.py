"""TalkoPartnerTelephonyClient tests: real in-process gRPC server + real client.

Fake servicer implements PartnerTelephonyService with talko's field numbers
(same .proto, independently vendored into both repos); the client parses them.
"""

import grpc
import pytest
import pytest_asyncio

from voiceai.grpc_client.client_services.partner_telephony_client import (
    TalkoPartnerTelephonyClient,
)
from voiceai.pub import partner_telephony_pb2
from voiceai.pub.partner_telephony_pb2_grpc import (
    PartnerTelephonyServiceServicer,
    add_PartnerTelephonyServiceServicer_to_server,
)


class FakePartnerTelephony(PartnerTelephonyServiceServicer):
    async def PlaceCall(self, request, context):
        if request.talko_api_key == "bad":
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid API key")
        return partner_telephony_pb2.PlaceCallResponse(call_id="call-123", message="ok")

    async def ListDids(self, request, context):
        if request.talko_api_key == "bad":
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid API key")
        return partner_telephony_pb2.ListDidsResponse(
            message="Success",
            dids=[partner_telephony_pb2.DidItem(did_number="917965263087", status="mapped", partner_id="7")],
        )

    async def ListAiAgentDids(self, request, context):
        return partner_telephony_pb2.ListAiAgentDidsResponse(
            message="Success",
            dids=[
                partner_telephony_pb2.DidItem(
                    did_number="917900000000", status="available", partner_id=request.partner_id
                )
            ],
        )


@pytest_asyncio.fixture
async def telephony_client():
    server = grpc.aio.server()
    add_PartnerTelephonyServiceServicer_to_server(FakePartnerTelephony(), server)
    port = server.add_insecure_port("localhost:0")
    await server.start()
    client = TalkoPartnerTelephonyClient(server_address=f"localhost:{port}")
    yield client
    await client.close_channel()
    await server.stop(grace=0)


class TestPlaceCall:
    @pytest.mark.asyncio
    async def test_returns_call_id_on_success(self, telephony_client):
        result = await telephony_client.place_call(
            talko_api_key="good", to_number="919812345678", dedicated_did="917900000000", voiceai_agent_id="agent-1"
        )
        assert result == {"call_id": "call-123", "message": "ok"}

    @pytest.mark.asyncio
    async def test_invalid_key_fails_closed_to_none(self, telephony_client):
        result = await telephony_client.place_call(
            talko_api_key="bad", to_number="919812345678", dedicated_did="917900000000"
        )
        assert result is None


class TestListDids:
    @pytest.mark.asyncio
    async def test_returns_parsed_dids(self, telephony_client):
        result = await telephony_client.list_dids(talko_api_key="good")
        assert result == [{"did_number": "917965263087", "status": "mapped", "partner_id": "7"}]

    @pytest.mark.asyncio
    async def test_invalid_key_fails_closed_to_none(self, telephony_client):
        result = await telephony_client.list_dids(talko_api_key="bad")
        assert result is None


class TestListAiAgentDids:
    @pytest.mark.asyncio
    async def test_returns_parsed_dids_for_partner(self, telephony_client):
        result = await telephony_client.list_ai_agent_dids("partner-7")
        assert result == [{"did_number": "917900000000", "status": "available", "partner_id": "partner-7"}]
