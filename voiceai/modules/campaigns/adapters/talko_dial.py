"""`DialProvider` over Talko's PlaceCall gRPC (never retries: a retry after an ambiguous failure can double-dial)."""

from __future__ import annotations

from typing import Any, Protocol

import grpc

from voiceai.modules.campaigns.ports import DialAccepted, DialRejected, DialResult

PLACE_CALL_TIMEOUT_SECONDS = 10.0
DEFINITE_REJECTIONS = {
    grpc.StatusCode.UNAUTHENTICATED: "auth",
    grpc.StatusCode.INVALID_ARGUMENT: "invalid",
    grpc.StatusCode.PERMISSION_DENIED: "forbidden",
}


class PlaceCallClient(Protocol):
    """The one client method this adapter needs (`PartnerTelephonyClient.place_call_once`)."""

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
    ) -> dict[str, Any]:
        """Place one call; raise on any failure."""


class TalkoDialProvider:
    """Places campaign calls through Talko, tagging each with the attempt id as `external_ref`."""

    def __init__(self, client: PlaceCallClient, timeout: float = PLACE_CALL_TIMEOUT_SECONDS) -> None:
        self._client, self._timeout = client, timeout

    async def place_call(
        self,
        *,
        to_e164: str,
        from_did: str | None,
        external_ref: str,
        agent_id: str,
        partner_id: str,
        max_call_seconds: int | None = None,
    ) -> DialResult:
        """Accepted -> call id (may be empty for AI-bridge calls); definite rejection -> reason; else raise."""
        try:
            response = await self._client.place_call_once(
                to_number=to_e164.lstrip("+"),
                dedicated_did=(from_did or "").lstrip("+"),
                voiceai_agent_id=agent_id,
                partner_id=partner_id,
                external_ref=external_ref,
                timeout=self._timeout,
                max_call_seconds=max_call_seconds,
            )
        except grpc.aio.AioRpcError as exc:
            reason = DEFINITE_REJECTIONS.get(exc.code())
            if reason is not None:
                return DialRejected(reason)
            raise  # unknown outcome (timeout, unavailable, internal): the dialer records `unknown`
        return DialAccepted(call_id=str(response.get("call_id") or ""))


def build_talko_provider(env: Any) -> TalkoDialProvider:
    """Real carrier path over Talko gRPC (needs TALKO_GRPC_HOST); lazy import binds the channel to the running loop."""
    if not env.talko_grpc_host:
        raise SystemExit("CAMPAIGN_DIAL_PROVIDER=talko needs TALKO_GRPC_HOST")
    from voiceai.grpc_client.client_services.partner_telephony_client import get_talko_partner_telephony_client

    return TalkoDialProvider(get_talko_partner_telephony_client())
