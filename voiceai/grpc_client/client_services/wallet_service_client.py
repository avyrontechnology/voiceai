"""gRPC client for console-core's WalletRPCService.

Console-core owns wallet balance/billing centrally (the same service Talko
already debits against for call charges). This client lets voiceai read a
partner's balance and debit per-call charges tagged service_name="obotaai",
instead of maintaining its own local, unenforced wallet ledger.
"""

from __future__ import annotations

import grpc
from grpc.aio import AioRpcError

from voiceai.grpc_client.console_ids import console_id_str
from voiceai.grpc_client.grpc_client import TalkoGRPCClient
from voiceai.common.logger import get_logger
from voiceai.pub import partner_wallet_pb2, partner_wallet_pb2_grpc

logger = get_logger("wallet_service_client")


class WalletServiceClient(TalkoGRPCClient):
    def __init__(self, server_address: str | None = None):
        super().__init__(server_address)
        self.stub = partner_wallet_pb2_grpc.WalletRPCServiceStub(self.channel)

    @TalkoGRPCClient.call_with_retry
    async def get_wallets_by_partner_ids(self, partner_ids: list) -> list[dict]:
        """Batch wallet lookup. Returns [] on transport failure (fails
        closed on balance, never assumes "unlimited" when console-core is
        unreachable)."""
        ids = [console_id_str(p) for p in partner_ids]
        logger.info(f"Sending GetWalletsByPartnerIds request for partner_ids={ids}")
        request = partner_wallet_pb2.GetWalletsByPartnerIdsRequest(partner_ids=ids)
        response = await self.stub.GetWalletsByPartnerIds(request)
        return [
            {
                "id": w.id,
                "partner_id": w.partner_id,
                "balance": w.balance,
                "currency": w.currency,
                "frozen_balance": w.frozen_balance,
                "is_active": w.is_active,
                "is_wallet_enabled": w.is_wallet_enabled,
            }
            for w in response.wallets
        ]

    @TalkoGRPCClient.call_with_retry
    async def debit_call_charge(
        self,
        *,
        partner_id,
        amount: float,
        currency: str,
        call_id: str,
        billed_minutes: float,
        description: str = "",
        service_name: str = "obotaai",
    ) -> dict | None:
        """Idempotent per-call debit, keyed on call_id. Safe to retry —
        console-core returns the original transaction (already_charged=True)
        rather than double-charging.
        """
        pid = console_id_str(partner_id)
        logger.info(f"Sending WalletDebit request partner_id={pid} call_id={call_id}")
        request = partner_wallet_pb2.WalletDebitRequest(
            partner_id=pid,
            amount=amount,
            currency=currency,
            call_id=call_id,
            billed_minutes=billed_minutes,
            description=description,
            service_name=service_name,
        )
        try:
            response = await self.stub.WalletDebit(request)
            return {
                "transaction_id": response.transaction_id,
                "amount": response.amount,
                "remaining_balance": response.remaining_balance,
                "already_charged": response.already_charged,
            }
        except AioRpcError as exc:
            logger.error(f"Error during WalletDebit call: {exc}")
            if exc.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION):
                # Wallet not provisioned / insufficient balance — caller
                # decides what to do (e.g. let the call proceed anyway vs.
                # block), this is not a transport failure to retry.
                return None
            raise

    async def charge_call_once(
        self, *, partner_id, call_id: str, duration_seconds: float, description: str = ""
    ) -> dict:
        """Server-priced, idempotent-per-call_id charge (`WalletChargeCall`). Errors propagate (callers retry:
        a replay of the same call_id returns the original transaction, so retries cannot double-charge)."""
        request = partner_wallet_pb2.WalletChargeCallRequest(
            partner_id=console_id_str(partner_id),
            service_name="obotaai",
            call_id=call_id,
            duration_seconds=duration_seconds,
            description=description,
        )
        response = await self.stub.WalletChargeCall(request, timeout=10.0)
        return {
            "outcome": partner_wallet_pb2.ChargeOutcome.Name(response.outcome),
            "transaction_id": response.transaction_id,
            "amount": response.amount,
            "billed_seconds": response.billed_seconds,
        }


_wallet_service_client: WalletServiceClient | None = None


def get_wallet_service_client() -> WalletServiceClient:
    global _wallet_service_client
    if _wallet_service_client is None:
        _wallet_service_client = WalletServiceClient()
    return _wallet_service_client


def reset_wallet_service_client() -> None:
    """Drop the cached singleton. Exists for tests: its gRPC channel binds to
    whichever asyncio event loop is running at construction time, and
    pytest-asyncio gives each test function a fresh one — reusing the
    channel across tests raises ``RuntimeError: Event loop is closed``.
    """
    global _wallet_service_client
    _wallet_service_client = None
