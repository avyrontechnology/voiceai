"""TalkoDialProvider: never retries, maps definite rejections, leaves ambiguity to the dialer."""

from __future__ import annotations

import grpc
import pytest

from voiceai.modules.campaigns.adapters.auth_partner import AuthStorePartnerResolver
from voiceai.modules.campaigns.adapters.talko_dial import TalkoDialProvider
from voiceai.modules.campaigns.ports import DialAccepted, DialRejected

PID = "0b8f3c1e-2d4a-4e6b-9c1d-7a5e3f2b1c0d"


class _Err(grpc.aio.AioRpcError):
    def __init__(self, code: grpc.StatusCode) -> None:
        self._code = code

    def code(self) -> grpc.StatusCode:
        return self._code


class _Client:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._result, self._error = result, error

    async def place_call_once(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return self._result


async def dial(client: _Client):
    return await TalkoDialProvider(client).place_call(
        to_e164="+919876543210", from_did="+917900000000", external_ref="att-1", agent_id="ag", partner_id="p-1"
    )


async def test_accepted_returns_call_id_and_sends_the_external_ref_once():
    client = _Client({"call_id": "cid-9", "message": "ok"})
    assert await dial(client) == DialAccepted("cid-9")
    assert len(client.calls) == 1
    assert client.calls[0] | {"timeout": 0} == {
        "to_number": "919876543210",
        "dedicated_did": "917900000000",
        "voiceai_agent_id": "ag",
        "partner_id": "p-1",
        "external_ref": "att-1",
        "max_call_seconds": None,
        "timeout": 0,
    }


async def test_empty_call_id_is_still_accepted_ai_bridge_calls_have_none():
    assert await dial(_Client({"call_id": "", "message": "ok"})) == DialAccepted("")


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (grpc.StatusCode.UNAUTHENTICATED, "auth"),
        (grpc.StatusCode.INVALID_ARGUMENT, "invalid"),
        (grpc.StatusCode.PERMISSION_DENIED, "forbidden"),
    ],
)
async def test_definite_rejections(code, reason):
    assert await dial(_Client(error=_Err(code))) == DialRejected(reason)


@pytest.mark.parametrize(
    "code", [grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.INTERNAL]
)
async def test_ambiguous_failures_propagate_so_the_attempt_becomes_unknown(code):
    client = _Client(error=_Err(code))
    with pytest.raises(grpc.aio.AioRpcError):
        await dial(client)
    assert len(client.calls) == 1, "never retried"


class _Store:
    def __init__(self, slug: str | None) -> None:
        self._slug = slug

    async def get_tenant(self, tenant_id: str):
        return None if self._slug is None else type("T", (), {"slug": self._slug})()


async def test_partner_resolver_accepts_only_partner_uuid_slugs():
    assert await AuthStorePartnerResolver(_Store(PID)).partner_for_tenant("t") == PID
    for slug in ("acme", "", "0B8F3C1E-2D4A-4E6B-9C1D-7A5E3F2B1C0D", "default"):
        assert await AuthStorePartnerResolver(_Store(slug)).partner_for_tenant("t") is None
    assert await AuthStorePartnerResolver(_Store(None)).partner_for_tenant("t") is None


async def test_max_call_seconds_is_forwarded_only_when_set():
    client = _Client({"call_id": "c", "message": "ok"})
    await TalkoDialProvider(client).place_call(
        to_e164="+919876543210", from_did=None, external_ref="a", agent_id="ag", partner_id="p", max_call_seconds=90
    )
    assert client.calls[0]["max_call_seconds"] == 90
