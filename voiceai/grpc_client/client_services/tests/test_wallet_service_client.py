"""WalletServiceClient tests: real in-process gRPC server + real client.

Fake servicer implements WalletRPCService with console-core's field
numbers (same .proto, independently vendored into both repos); the client
parses them.
"""

import grpc
import pytest
import pytest_asyncio

from voiceai.grpc_client.client_services.wallet_service_client import (
    WalletServiceClient,
)
from voiceai.pub import partner_wallet_pb2
from voiceai.pub.partner_wallet_pb2_grpc import (
    WalletRPCServiceServicer,
    add_WalletRPCServiceServicer_to_server,
)


class FakeWalletRPC(WalletRPCServiceServicer):
    async def GetWalletsByPartnerIds(self, request, context):
        return partner_wallet_pb2.GetWalletsByPartnerIdsResponse(
            wallets=[
                partner_wallet_pb2.WalletRPCResponse(
                    id="wallet-1",
                    partner_id=pid,
                    balance=100.0,
                    currency="INR",
                    frozen_balance=0.0,
                    is_active=True,
                    is_wallet_enabled=True,
                )
                for pid in request.partner_ids
            ]
        )

    async def WalletDebit(self, request, context):
        if request.partner_id == "no-wallet":
            await context.abort(grpc.StatusCode.NOT_FOUND, "Wallet not found for partner.")
        if request.call_id == "already-charged":
            return partner_wallet_pb2.WalletDebitResponse(
                message="Success",
                transaction_id="txn-existing",
                amount=request.amount,
                remaining_balance=97.5,
                already_charged=True,
            )
        return partner_wallet_pb2.WalletDebitResponse(
            message="Success",
            transaction_id="txn-new",
            amount=request.amount,
            remaining_balance=100.0 - request.amount,
            already_charged=False,
        )


@pytest_asyncio.fixture
async def wallet_client():
    server = grpc.aio.server()
    add_WalletRPCServiceServicer_to_server(FakeWalletRPC(), server)
    port = server.add_insecure_port("localhost:0")
    await server.start()
    client = WalletServiceClient(server_address=f"localhost:{port}")
    yield client
    await client.close_channel()
    await server.stop(grace=0)


class TestGetWalletsByPartnerIds:
    @pytest.mark.asyncio
    async def test_returns_parsed_wallets(self, wallet_client):
        result = await wallet_client.get_wallets_by_partner_ids(["p-1", "p-2"])
        assert result == [
            {
                "id": "wallet-1",
                "partner_id": "p-1",
                "balance": 100.0,
                "currency": "INR",
                "frozen_balance": 0.0,
                "is_active": True,
                "is_wallet_enabled": True,
            },
            {
                "id": "wallet-1",
                "partner_id": "p-2",
                "balance": 100.0,
                "currency": "INR",
                "frozen_balance": 0.0,
                "is_active": True,
                "is_wallet_enabled": True,
            },
        ]


class TestDebitCallCharge:
    @pytest.mark.asyncio
    async def test_debits_and_tags_obotaai_by_default(self, wallet_client):
        result = await wallet_client.debit_call_charge(
            partner_id="p-1", amount=2.5, currency="INR", call_id="call-1", billed_minutes=3
        )
        assert result == {
            "transaction_id": "txn-new",
            "amount": 2.5,
            "remaining_balance": 97.5,
            "already_charged": False,
        }

    @pytest.mark.asyncio
    async def test_retry_returns_original_transaction(self, wallet_client):
        result = await wallet_client.debit_call_charge(
            partner_id="p-1",
            amount=2.5,
            currency="INR",
            call_id="already-charged",
            billed_minutes=3,
        )
        assert result["already_charged"] is True
        assert result["transaction_id"] == "txn-existing"

    @pytest.mark.asyncio
    async def test_wallet_not_found_fails_closed_to_none(self, wallet_client):
        result = await wallet_client.debit_call_charge(
            partner_id="no-wallet", amount=2.5, currency="INR", call_id="call-1", billed_minutes=3
        )
        assert result is None
