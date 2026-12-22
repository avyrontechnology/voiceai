"""gRPC client for talko's PartnerTelephonyService.

Opposite direction from auth_service_client.py: talko is the server here,
replacing the REST calls voiceai's trunk/engine used to make directly
against talko-service (POST /call, GET /dids/list-dids,
GET /dids/list-ai-agent-dids).
"""

from __future__ import annotations

import grpc
from grpc.aio import AioRpcError

from voiceai.core.environment import get_environment
from voiceai.grpc_client.grpc_client import TalkoGRPCClient
from voiceai.common.logger import get_logger
from voiceai.pub import partner_telephony_pb2, partner_telephony_pb2_grpc

logger = get_logger("talko_telephony_client")


class TalkoPartnerTelephonyClient(TalkoGRPCClient):
    def __init__(self, server_address: str | None = None):
        env = get_environment()
        super().__init__(
            server_address,
            host=env.talko_grpc_host,
            port=env.talko_grpc_port,
            api_key=env.talko_grpc_api_key,
        )
        self.stub = partner_telephony_pb2_grpc.PartnerTelephonyServiceStub(self.channel)

    @TalkoGRPCClient.call_with_retry
    async def place_call(
        self,
        *,
        talko_api_key: str = "",
        to_number: str,
        dedicated_did: str,
        voiceai_agent_id: str = "",
        partner_id: str | None = None,
        external_ref: str | None = None,
    ) -> dict | None:
        logger.info(f"Sending PlaceCall request to_number={to_number}")
        request = partner_telephony_pb2.PlaceCallRequest(
            talko_api_key=talko_api_key,
            to_number=to_number,
            dedicated_did=dedicated_did,
            voiceai_agent_id=voiceai_agent_id,
            **({"partner_id": partner_id} if partner_id else {}),
            **({"external_ref": external_ref} if external_ref else {}),
        )
        try:
            response = await self.stub.PlaceCall(request)
            return {"call_id": response.call_id, "message": response.message}
        except AioRpcError as exc:
            logger.error(f"Error during PlaceCall call: {exc}")
            if exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                return None
            raise

    async def place_call_once(
        self,
        *,
        to_number: str,
        dedicated_did: str,
        voiceai_agent_id: str,
        partner_id: str,
        external_ref: str,
        timeout: float,
        max_call_seconds: int | None = None,
    ) -> dict:
        """Single, never-retried PlaceCall for campaigns.

        `place_call` retries gRPC errors and maps failures to `None`; for a dialer that can double-dial a
        customer whose first call actually went out. Here every failure propagates as `AioRpcError` and the
        caller decides: UNAUTHENTICATED / INVALID_ARGUMENT are definite rejections, anything else is unknown.
        """
        request = partner_telephony_pb2.PlaceCallRequest(
            to_number=to_number,
            dedicated_did=dedicated_did,
            voiceai_agent_id=voiceai_agent_id,
            partner_id=partner_id,
            external_ref=external_ref,
            **({"max_call_seconds": max_call_seconds} if max_call_seconds else {}),
        )
        response = await self.stub.PlaceCall(request, timeout=timeout)
        return {"call_id": response.call_id, "message": response.message}

    async def get_call_by_ref(self, *, partner_id: str, external_ref: str, timeout: float) -> dict:
        """Read-only, single attempt: every failure propagates so the reconciler just tries again next round."""
        request = partner_telephony_pb2.GetCallByRefRequest(partner_id=partner_id, external_ref=external_ref)
        response = await self.stub.GetCallByRef(request, timeout=timeout)
        return {
            "found": response.found,
            "finished": response.finished,
            "call_id": response.call_id,
            "call_status": response.call_status,
            "talk_time": response.talk_time,
            "total_call_duration": response.total_call_duration,
            "call_recording": response.call_recording,
            "hangup_cause": response.hangup_cause,
            "hangup_by": response.hangup_by,
        }

    @TalkoGRPCClient.call_with_retry
    async def list_dids(self, *, talko_api_key: str, limit: int = 200) -> list[dict] | None:
        logger.info("Sending ListDids request")
        request = partner_telephony_pb2.ListDidsRequest(talko_api_key=talko_api_key, limit=limit)
        try:
            response = await self.stub.ListDids(request)
            return [{"did_number": d.did_number, "status": d.status, "partner_id": d.partner_id} for d in response.dids]
        except AioRpcError as exc:
            logger.error(f"Error during ListDids call: {exc}")
            if exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                return None
            raise

    @TalkoGRPCClient.call_with_retry
    async def list_ai_agent_dids(self, partner_id: str) -> list[dict]:
        logger.info(f"Sending ListAiAgentDids request partner_id={partner_id}")
        request = partner_telephony_pb2.ListAiAgentDidsRequest(partner_id=partner_id)
        response = await self.stub.ListAiAgentDids(request)
        return [{"did_number": d.did_number, "status": d.status, "partner_id": d.partner_id} for d in response.dids]


_talko_partner_telephony_client: TalkoPartnerTelephonyClient | None = None


def get_talko_partner_telephony_client() -> TalkoPartnerTelephonyClient:
    global _talko_partner_telephony_client
    if _talko_partner_telephony_client is None:
        _talko_partner_telephony_client = TalkoPartnerTelephonyClient()
    return _talko_partner_telephony_client


def reset_talko_partner_telephony_client() -> None:
    """Drop the cached singleton. Exists for tests: its gRPC channel binds to
    whichever asyncio event loop is running at construction time, and
    pytest-asyncio gives each test function a fresh one — reusing the
    channel across tests raises ``RuntimeError: Event loop is closed``.
    """
    global _talko_partner_telephony_client
    _talko_partner_telephony_client = None
