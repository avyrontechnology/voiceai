"""Talko trunk for voiceai — place PSTN calls through talko-service.

Mirrors the Twilio/Plivo telephony servers, but instead of driving a CPaaS
directly it asks Talko (Tata Tele) to dial:

    POST /talko/call {agent_id, recipient_phone_number}
        -> Talko POST /call {enable_ai_bridge: true, dedicated_did,
                             context_data: {voiceai_agent_id}}
        -> Tata dials the customer; on answer Tata streams media to Talko's
           PSTN socket, which relays it to the agent's call socket on the
           single app (see talko-service src/components/pstn/voiceai_relay.py).

No TwiML/connect callback is needed: Tata's stream URL is Talko's static
PSTN endpoint (vendor_config callback), not a per-call URL like Twilio.

This trunk builds no websocket URL and holds no voiceai credential: the relay
in talko-service opens the media socket, so it must speak the single app's
contract (spec 0054; the quickstart contract it was written against is retired):

    mint    POST {VOICEAI_API_BASE_URL}/auth/ws-ticket, Bearer VOICEAI_API_KEY
            -> the ticket is at ["data"]["ticket"] of the JSON envelope
    socket  {VOICEAI_WS_BASE_URL}/chat/v1/{agent_id}?ticket=<ticket>
            (the parameter is `ticket`; `token` is closed with code 4401)

with VOICEAI_API_BASE_URL = http://voiceai-app:5001/api/v1 and
VOICEAI_WS_BASE_URL = ws://voiceai-app:5001/api/v1 in talko-service's
environment (both carry the /api/v1 prefix — bare paths are gone), and
VOICEAI_API_KEY an API key whose owner's role carries calls:write.

Env:
    TALKO_API_BASE_URL  e.g. http://talko-service:8003/talko-service/v1
    TALKO_API_KEY       Talko partner API key (tkp_live_*, sent as API-KEY)
    TALKO_AI_DID        Dedicated DID (caller id) for AI-bridge dials
    TALKO_PARTNER_ID    Default partner_id (overridable per request)
"""

import logging
import os

import grpc
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

# Lightweight reuse only: the generated stubs and the (pure-grpc, no heavy
# deps) auth interceptor — never the main app's client/environment modules,
# which would pull this deliberately thin trunk into the full dependency
# graph it's built to avoid.
from voiceai.grpc_client.auth_interceptor import TalkoApiKeyClientInterceptor
from voiceai.pub import partner_telephony_pb2, partner_telephony_pb2_grpc

logger = logging.getLogger("trunk.talko")

app = FastAPI()
load_dotenv()

port = 8004

talko_api_base_url = os.getenv("TALKO_API_BASE_URL", "http://localhost:8003/talko-service/v1").rstrip("/")
talko_api_key = os.getenv("TALKO_API_KEY", "")
talko_ai_did = os.getenv("TALKO_AI_DID", "")
talko_partner_id = os.getenv("TALKO_PARTNER_ID", "")

talko_grpc_host = os.getenv("TALKO_GRPC_HOST", "")
talko_grpc_port = os.getenv("TALKO_GRPC_PORT", "50052")
talko_grpc_api_key = os.getenv("TALKO_GRPC_API_KEY", "talko-key")

_grpc_stub = None


def _get_grpc_stub():
    global _grpc_stub
    if _grpc_stub is None:
        address = f"{talko_grpc_host or 'localhost'}:{talko_grpc_port}"
        channel = grpc.aio.insecure_channel(
            address, interceptors=[TalkoApiKeyClientInterceptor(api_key=talko_grpc_api_key)]
        )
        _grpc_stub = partner_telephony_pb2_grpc.PartnerTelephonyServiceStub(channel)
    return _grpc_stub


class TalkoCallDetails(BaseModel):
    agent_id: str = Field(..., description="voiceai agent id that will handle the call.")
    recipient_phone_number: str = Field(..., description="Customer number to dial (e.g. 919812345678).")
    caller_did: str = Field(default="", description="Override for the dedicated DID (defaults to TALKO_AI_DID).")
    partner_id: str = Field(default="", description="Override for TALKO_PARTNER_ID.")
    talko_api_key: str = Field(
        default="",
        description="Talko partner API key for this call (defaults to TALKO_API_KEY env). Lets each UI user dial with their own key.",
    )


class TalkoHangupDetails(BaseModel):
    call_id: str = Field(..., description="Vendor call_id to hang up (from /talko/call response when present).")
    talko_api_key: str = Field(default="", description="Talko partner API key (defaults to TALKO_API_KEY env).")


class ErrorResponse(BaseModel):
    detail: str = Field(..., description="Error description message.")


def _headers(api_key: str = "") -> dict:
    key = api_key.strip() or talko_api_key
    return {"API-KEY": key, "Content-Type": "application/json"}


def _require_key(api_key: str = "") -> str:
    key = api_key.strip() or talko_api_key
    if not key:
        raise HTTPException(
            status_code=400,
            detail="No Talko API key: pass talko_api_key or configure TALKO_API_KEY.",
        )
    return key


@app.post(
    "/talko/call",
    summary="Initiate Outbound Call via Talko (Tata Tele)",
    description="Asks talko-service to dial the recipient; Tata streams the answered call back to Talko, which relays media to the voiceai agent.",
    tags=["Talko Telephony"],
    responses={
        200: {"description": "Call initiated successfully."},
        400: {"model": ErrorResponse, "description": "Missing agent_id / phone / DID / credentials."},
        502: {"model": ErrorResponse, "description": "talko-service unreachable or rejected the request."},
    },
)
async def make_call(call_details: TalkoCallDetails):
    did = call_details.caller_did or talko_ai_did
    partner_id = call_details.partner_id or talko_partner_id
    api_key = _require_key(call_details.talko_api_key)
    if not call_details.agent_id or not call_details.recipient_phone_number:
        raise HTTPException(status_code=400, detail="agent_id and recipient_phone_number are required.")
    if not did:
        raise HTTPException(status_code=400, detail="No dedicated DID: set caller_did or TALKO_AI_DID.")

    request = partner_telephony_pb2.PlaceCallRequest(
        talko_api_key=api_key,
        to_number=call_details.recipient_phone_number,
        dedicated_did=did,
        voiceai_agent_id=call_details.agent_id,
        **({"partner_id": partner_id} if partner_id else {}),
    )
    try:
        response = await _get_grpc_stub().PlaceCall(request)
    except grpc.aio.AioRpcError as e:
        if e.code() == grpc.StatusCode.UNAUTHENTICATED:
            logger.warning("talko-service rejected dial (invalid key)")
            raise HTTPException(status_code=502, detail="talko-service rejected the request.") from e
        logger.warning("talko-service unreachable (%s)", e.code())
        raise HTTPException(status_code=502, detail="talko-service unreachable.") from e
    return {"status": "initiated", "talko_response": {"call_id": response.call_id, "message": response.message}}


@app.post(
    "/talko/hangup",
    summary="Hang up a Talko call",
    description="Passthrough to talko-service hangup for AI-bridge calls.",
    tags=["Talko Telephony"],
)
async def hangup_call(details: TalkoHangupDetails):
    api_key = _require_key(details.talko_api_key)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "{}/call/hangup".format(talko_api_base_url),
                headers=_headers(api_key),
                json={"call_id": details.call_id, "enable_ai_bridge": True},
            )
    except httpx.HTTPError as e:
        logger.warning("talko-service unreachable (%s)", type(e).__name__)
        raise HTTPException(status_code=502, detail="talko-service unreachable.") from e
    if resp.status_code >= 400:
        logger.warning("talko-service rejected hangup (HTTP %s)", resp.status_code)
        raise HTTPException(status_code=502, detail="talko-service rejected the request.")
    return {"status": "ok", "talko_response": resp.json()}


@app.get(
    "/talko/health",
    summary="Talko trunk health",
    description="Checks reachability of talko-service (public /health endpoint).",
    tags=["Talko Telephony"],
)
async def talko_health():
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get("{}/health".format(talko_api_base_url))
        return {"talko_reachable": resp.status_code == 200, "talko_status": resp.json()}
    except httpx.HTTPError as e:
        logger.warning("talko-service unreachable (%s)", type(e).__name__)
        raise HTTPException(status_code=502, detail="talko-service unreachable.") from e
