"""Pull path for outcomes the webhook never delivered: ask Talko for the call by its `external_ref`.

Read-only. It returns a report only for a call Talko reports as finished; anything else (unknown call,
still ringing, Talko down) is `None`, so the reconciler simply asks again next round and never guesses.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

import grpc

from voiceai.common.logger import get_logger
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.outcomes import classify, outcome_detail
from voiceai.modules.campaigns.models import Attempt
from voiceai.modules.campaigns.ports import OutcomeReport

logger: logging.Logger = get_logger(C.MODULE_NAME)

LOOKUP_TIMEOUT_SECONDS = 5.0


class CallLookupClient(Protocol):
    """The slice of the Talko client this adapter needs."""

    async def get_call_by_ref(self, *, partner_id: str, external_ref: str, timeout: float) -> dict[str, Any]:
        """One call's stored result."""
        ...


class TalkoOutcomeSource:
    """`OutcomeSource` over Talko's `GetCallByRef`."""

    def __init__(self, client: CallLookupClient, timeout: float = LOOKUP_TIMEOUT_SECONDS) -> None:
        self._client, self._timeout = client, timeout

    async def fetch(self, attempt: Attempt) -> OutcomeReport | None:
        """The final outcome for this attempt, or None when Talko cannot tell yet."""
        if not attempt.partner_id:
            return None
        try:
            found = await self._client.get_call_by_ref(
                partner_id=attempt.partner_id, external_ref=attempt.attempt_id, timeout=self._timeout
            )
        except (grpc.aio.AioRpcError, TimeoutError):
            logger.warning("talko call lookup failed", extra={"attempt_id": attempt.attempt_id})
            return None
        if not found.get("found") or not found.get("finished"):
            return None
        return classify(found.get("call_status"), found.get("talk_time"), outcome_detail(found))


def build_talko_outcome_source() -> TalkoOutcomeSource:
    """Wire the real client (the worker already requires Talko's gRPC host for dialing)."""
    from voiceai.grpc_client.client_services.partner_telephony_client import get_talko_partner_telephony_client

    return TalkoOutcomeSource(get_talko_partner_telephony_client())
