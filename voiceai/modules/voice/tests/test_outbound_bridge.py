"""Outbound bridge units: legacy runners stubbed, mapping asserted (specs 0008/0009).

The bridge is the only file allowed to touch legacy code, so these tests pin
exactly what crosses the seam: resolved credentials flow into the legacy call,
legacy executions map onto `DialOutcome`, background tasks are retained, and
partner fetch maps/forwards correctly. No network anywhere.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import voiceai.modules.voice.adapters.outbound as bridge
from voiceai.modules.voice.ports.outbound import OutboundDialPort


class _LegacyExecution:
    """Minimal legacy Execution shape the bridge reads."""

    def __init__(self, **fields: Any) -> None:
        self.id = fields.get("execution_id", "exec-1")
        self.status = fields.get("status")
        self.summary = fields.get("summary")
        self.from_number = fields.get("from_number")


class _Status:
    value = "in_progress"


class _CompletedStatus:
    value = "completed"


class _QueuedStatus:
    value = "queued"


async def test_dial_trunk_forwards_resolved_credentials(monkeypatch) -> None:
    """Resolved key/DID/partner ride the legacy call; outcome maps back."""
    seen: dict[str, Any] = {}

    async def fake_dial(store: Any, **kwargs: Any) -> _LegacyExecution:
        seen.update(kwargs)
        return _LegacyExecution(execution_id="exec-9", status=_Status(), summary="Dialed.", from_number="+911")

    monkeypatch.setattr(bridge, "_legacy_dial_via_talko", fake_dial)
    outcome = await bridge.dial_trunk_call(
        agent_id="a",
        to_number="919812345678",
        from_number="91804",
        talko_api_key="tkp_x",
        partner_id="2",
        talko_api_base_url="https://talko.test/v1",
        variables={"a": 1},
    )
    assert seen["agent_id"] == "a"
    assert seen["from_number"] == "91804"
    assert seen["talko_api_key"] == "tkp_x"
    assert seen["partner_id"] == "2"
    assert seen["variables"] == {"a": 1}
    assert outcome.execution_id == "exec-9"
    assert outcome.status == "in_progress"
    assert isinstance(bridge.OutboundDialBridge(), OutboundDialPort)


async def test_simulated_inline_maps_completed(monkeypatch) -> None:
    """Inline simulated runs map the legacy completed execution."""
    from voiceai.platform import models as legacy_models

    async def fake_run(store: Any, **kwargs: Any) -> _LegacyExecution:
        assert kwargs["delay_scale"] == 0
        return _LegacyExecution(execution_id="exec-s", status=_CompletedStatus(), from_number=None)

    monkeypatch.setattr(bridge, "_legacy_run_simulated_call", fake_run)
    outcome = await bridge.run_simulated_call_inline(agent_id="a", to_number="919812345678")
    assert (outcome.execution_id, outcome.status) == ("exec-s", "completed")
    assert legacy_models.ExecutionStatus.COMPLETED.value == "completed"


async def test_simulated_background_queues_and_retains(monkeypatch) -> None:
    """Background runs return queued immediately and retain the task."""
    started: asyncio.Event = asyncio.Event()

    async def fake_progress(store: Any, execution_id: str, delay_scale: float) -> None:
        started.set()

    monkeypatch.setattr(bridge, "_legacy_progress_simulated_call", fake_progress)
    before = len(bridge._background_tasks)
    outcome = await bridge.start_simulated_call_background(agent_id="a", to_number="919812345678")
    assert outcome.status == "queued"
    assert len(bridge._background_tasks) == before + 1
    await asyncio.wait_for(started.wait(), timeout=5)


def _patch_telephony_client(monkeypatch, fake_client) -> None:
    """fetch_partner_dids imports get_talko_partner_telephony_client lazily
    (inline, each call) — patch it at its source module, not on `bridge`."""
    import voiceai.grpc_client.client_services.partner_telephony_client as telephony_client_mod

    monkeypatch.setattr(telephony_client_mod, "get_talko_partner_telephony_client", lambda: fake_client)


async def test_fetch_partner_dids_maps_and_orders(monkeypatch) -> None:
    """Fetch normalizes digits, orders Mapped first, derives the partner id."""
    seen: dict[str, Any] = {}

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict]:
            seen["talko_api_key"] = talko_api_key
            return [
                {"did_number": "+91 79802-12345", "status": "Available", "partner_id": "7"},
                {"did_number": "917965263087", "status": "Mapped", "partner_id": "7"},
                {"did_number": "n/a", "status": "Mapped", "partner_id": "7"},
            ]

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    preview = await bridge.fetch_partner_dids(talko_api_key="tkp_live_x", talko_api_base_url="https://talko.test/v1/")
    assert seen["talko_api_key"] == "tkp_live_x"
    assert preview["dids"] == ["917965263087", "917980212345"]
    assert preview["partner_id"] == "7"


async def test_fetch_partner_dids_ai_agent_fallback_with_hint(monkeypatch) -> None:
    """AI-agent DIDs (ListAiAgentDids) merge when ListDids is empty (partner 2)."""
    calls: list[str] = []

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict]:
            calls.append("list_dids")
            return []

        async def list_ai_agent_dids(self, partner_id: str) -> list[dict]:
            calls.append("list_ai_agent_dids")
            assert partner_id == "2"
            return [{"did_number": "917965263087", "status": "Mapped", "partner_id": "2"}]

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    preview = await bridge.fetch_partner_dids(
        talko_api_key="tkp_live_x", talko_api_base_url="https://talko.test/v1/", partner_id_hint="2"
    )
    assert preview["dids"] == ["917965263087"]
    assert preview["partner_id"] == "2"
    assert "list_ai_agent_dids" in calls


async def test_fetch_partner_dids_console_key_finds_ai_agent_numbers_without_a_hint(monkeypatch) -> None:
    """A ck_live_ key names its partner, so AI-agent numbers show without typing a partner id."""
    import voiceai.modules.voice.adapters.outbound as outbound_mod

    asked: list[str] = []

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict]:
            return []  # Talko's normal pool is empty for this partner

        async def list_ai_agent_dids(self, partner_id: str) -> list[dict]:
            asked.append(partner_id)
            return [{"did_number": "917948568679", "status": "Mapped", "partner_id": partner_id}]

    async def _partner(key: str) -> str:
        return "30d66f1f-0f13-44e2-aa3d-31f4541e6d43"

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    monkeypatch.setattr(outbound_mod, "_console_key_partner", _partner)
    preview = await bridge.fetch_partner_dids(talko_api_key="ck_live_abc", talko_api_base_url="https://talko.test/v1/")
    assert preview["dids"] == ["917948568679"]
    assert asked == ["30d66f1f-0f13-44e2-aa3d-31f4541e6d43"]


async def test_fetch_partner_dids_legacy_key_does_not_call_console(monkeypatch) -> None:
    import voiceai.modules.voice.adapters.outbound as outbound_mod

    async def _boom(key: str) -> str:
        raise AssertionError("console must not be asked for a tkp_ key")

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict]:
            return [{"did_number": "917965263087", "status": "Mapped", "partner_id": "7"}]

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    monkeypatch.setattr(outbound_mod, "_console_key_partner", _boom)
    preview = await bridge.fetch_partner_dids(talko_api_key="tkp_live_x", talko_api_base_url="https://talko.test/v1/")
    assert preview["dids"] == ["917965263087"]


async def test_fetch_partner_dids_bad_key_is_client_error(monkeypatch) -> None:
    """An invalid partner key (server UNAUTHENTICATED, client returns None) becomes a client-safe error."""
    from voiceai.modules.voice.errors import PlaceCallError

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict] | None:
            return None

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    with pytest.raises(PlaceCallError) as exc_info:
        await bridge.fetch_partner_dids(talko_api_key="bad", talko_api_base_url="https://talko.test/v1")
    assert "bad" not in str(exc_info.value)


async def test_fetch_partner_dids_transport_is_dependency_error(monkeypatch) -> None:
    """Transport failures surface retryable dependency errors."""
    from voiceai.common.errors import DependencyUnavailableError

    class _FakeTelephonyClient:
        async def list_dids(self, *, talko_api_key: str, limit: int) -> list[dict]:
            raise RuntimeError("down")

    _patch_telephony_client(monkeypatch, _FakeTelephonyClient())
    with pytest.raises(DependencyUnavailableError):
        await bridge.fetch_partner_dids(talko_api_key="k", talko_api_base_url="https://talko.test/v1")


async def test_bridge_passes_the_callers_tenant_to_progression(monkeypatch) -> None:
    """The queued progression carries an explicit tenant (spec 0026, M4)."""
    from voiceai.common.tenancy import TenantContext, bind_tenant
    from voiceai.modules.voice.adapters.outbound import OutboundDialBridge

    seen: dict[str, object] = {}

    class _Registry:
        def start(self, coro, **kwargs):
            seen.update(kwargs)
            coro.close()
            return None

    async def fake_progress(store: Any, execution_id: str, delay_scale: float) -> None:
        raise AssertionError("must not run")

    monkeypatch.setattr(bridge, "_legacy_progress_simulated_call", fake_progress)
    dial_bridge = OutboundDialBridge(tasks=_Registry())  # type: ignore[arg-type]
    with bind_tenant(TenantContext(tenant_id="acme", request_id="r-1")):
        outcome = await dial_bridge.start_simulated_call_background(agent_id="a", to_number="919812345678")

    assert outcome.status == "queued"
    tenant = seen.get("tenant")
    assert isinstance(tenant, TenantContext)
    assert tenant.tenant_id == "acme"
