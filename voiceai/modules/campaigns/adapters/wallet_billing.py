"""`BillingPort` over console-core's WalletChargeCall (server-priced, idempotent per charge_ref)."""

from __future__ import annotations

from typing import Any, Protocol

import grpc

from voiceai.modules.campaigns.ports import BillingRejected, ChargeResult

NOTHING_BILLED = {"NOT_CONNECTED", "ZERO_AMOUNT"}
REFUSALS = {grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION, grpc.StatusCode.PERMISSION_DENIED}


class ChargeClient(Protocol):
    """`WalletServiceClient.charge_call_once`."""

    async def charge_call_once(
        self, *, partner_id: str, call_id: str, duration_seconds: float, description: str = ""
    ) -> dict[str, Any]:
        """Charge; raise on any failure."""


class WalletBilling:
    """Charges answered campaign calls; pre-dial balance gating is a later phase (always affordable)."""

    def __init__(self, client: ChargeClient) -> None:
        self._client = client

    async def can_afford(self, campaign: object) -> bool:
        """Not gated yet."""
        return True

    async def charge_call(self, *, partner_id: str, charge_ref: str, talk_seconds: int) -> ChargeResult:
        """One idempotent charge. No wallet / insufficient balance -> BillingRejected; transport errors propagate."""
        try:
            reply = await self._client.charge_call_once(
                partner_id=partner_id,
                call_id=charge_ref,
                duration_seconds=float(talk_seconds),
                description="Campaign call",
            )
        except grpc.aio.AioRpcError as exc:
            if exc.code() in REFUSALS:
                raise BillingRejected(str(exc.code())) from exc
            raise
        if reply.get("outcome") in NOTHING_BILLED:
            return ChargeResult(charged=False)
        return ChargeResult(charged=True, transaction_id=reply.get("transaction_id") or None)


def build_wallet_billing() -> WalletBilling:
    """Real billing over console-core gRPC (lazy import: the channel binds to the running event loop)."""
    from voiceai.grpc_client.client_services.wallet_service_client import get_wallet_service_client

    return WalletBilling(get_wallet_service_client())
