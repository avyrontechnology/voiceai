"""TalkoAuthServiceClient tests: real in-process gRPC server + real client.

Fake servicer implements AuthService with console-core's field numbers
(same .proto, independently vendored into both repos); the client parses
them. Covers validate_token (previously untested, and recently fixed to
stop swallowing transport failures) and the two methods added for the
Phase 2 console-core-identity backfill (list_partners,
get_active_users_by_partner_id).
"""

import asyncio
import time

import grpc
import pytest
import pytest_asyncio

from voiceai.grpc_client.client_services.auth_service_client import (
    TalkoAuthServiceClient,
)
from voiceai.pub import auth_pb2
from voiceai.pub.auth_pb2_grpc import (
    AuthServiceServicer,
    add_AuthServiceServicer_to_server,
)


class FakeAuthService(AuthServiceServicer):
    async def ValidateToken(self, request, context):
        token = request.mbody.token
        if token == "unavailable":
            await context.abort(grpc.StatusCode.UNAVAILABLE, "console-core is down")
        if token == "hangs":
            await asyncio.sleep(10)
        if token in ("bad", "expired"):
            # Matches console-core's real behavior: a bad/expired token is a
            # normal response with is_active=False, never a gRPC error.
            return auth_pb2.ValidateTokenResponse(is_active=False)
        return auth_pb2.ValidateTokenResponse(
            is_active=True, user_id="u-1", session_id="sess-1", partner_id="p-1"
        )

    async def ListPartners(self, request, context):
        partners = [
            auth_pb2.PartnerSummary(partner_id="p-1", name="Acme", is_active=True),
            auth_pb2.PartnerSummary(partner_id="p-2", name="Retired Co", is_active=False),
        ]
        if request.HasField("is_active_only") and request.is_active_only:
            partners = [p for p in partners if p.is_active]
        return auth_pb2.ListPartnersResponse(message="ok", partners=partners)

    async def GetActiveUsersByPartnerId(self, request, context):
        if request.partner_id == "empty":
            return auth_pb2.GetUserDetailsByPartnerIdResponse(message="ok", users=[])
        return auth_pb2.GetUserDetailsByPartnerIdResponse(
            message="ok",
            users=[
                auth_pb2.ActiveUserDetails(
                    id="u-1",
                    name="Ada",
                    email="ada@example.com",
                    role="admin",
                    role_hierarchy=2,
                    role_data_scope="ALL",
                )
            ],
        )


@pytest_asyncio.fixture
async def auth_client():
    server = grpc.aio.server()
    add_AuthServiceServicer_to_server(FakeAuthService(), server)
    port = server.add_insecure_port("localhost:0")
    await server.start()
    client = TalkoAuthServiceClient(server_address=f"localhost:{port}")
    yield client
    await client.close_channel()
    await server.stop(grace=0)




class TestValidateToken:
    @pytest.mark.asyncio
    async def test_valid_token_returns_parsed_payload(self, auth_client):
        result = await auth_client.validate_token("good-token")
        assert result == {
            "is_active": True,
            "user_session_id": "sess-1",
            "user_id": "u-1",
            "partner_id": "p-1",
        }

    @pytest.mark.asyncio
    async def test_inactive_token_is_none(self, auth_client):
        result = await auth_client.validate_token("expired")
        assert result is None

    @pytest.mark.asyncio
    async def test_transport_failure_propagates(self, auth_client):
        """A console-core outage must raise, never silently resolve as an
        invalid token — this is the bug fixed alongside this test."""
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await auth_client.validate_token("unavailable")
        assert exc_info.value.code() == grpc.StatusCode.UNAVAILABLE

    @pytest.mark.asyncio
    async def test_unresponsive_server_fails_fast_instead_of_hanging(self, auth_client):
        """A console-core that accepts the connection but never replies must
        still raise DEADLINE_EXCEEDED within the configured default timeout
        (CONSOLE_GRPC_TIMEOUT_S, 5s by default) — not hang indefinitely.
        This is exactly the production bug found scoping Phase D's cutover:
        validate_token has no @call_with_retry (deliberately — see its
        docstring), so with no per-call deadline it had nothing to bound it
        at all."""
        start = time.monotonic()
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await auth_client.validate_token("hangs")
        elapsed = time.monotonic() - start
        assert exc_info.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        assert elapsed < 8.0, f"should fail near the 5s default deadline, took {elapsed}s"


class TestListPartners:
    @pytest.mark.asyncio
    async def test_returns_all_partners_by_default(self, auth_client):
        result = await auth_client.list_partners()
        assert result == [
            {"partner_id": "p-1", "name": "Acme", "is_active": True},
            {"partner_id": "p-2", "name": "Retired Co", "is_active": False},
        ]

    @pytest.mark.asyncio
    async def test_is_active_only_filters(self, auth_client):
        result = await auth_client.list_partners(is_active_only=True)
        assert result == [{"partner_id": "p-1", "name": "Acme", "is_active": True}]


class TestGetActiveUsersByPartnerId:
    @pytest.mark.asyncio
    async def test_returns_parsed_users(self, auth_client):
        result = await auth_client.get_active_users_by_partner_id("p-1")
        assert result == [
            {
                "user_id": "u-1",
                "name": "Ada",
                "email": "ada@example.com",
                "role": "admin",
                "role_hierarchy": 2,
                "role_data_scope": "ALL",
            }
        ]

    @pytest.mark.asyncio
    async def test_empty_partner_returns_empty_list(self, auth_client):
        result = await auth_client.get_active_users_by_partner_id("empty")
        assert result == []
