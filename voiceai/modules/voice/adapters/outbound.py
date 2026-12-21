"""Outbound-dial bridge to the legacy call runners (spec 0008).

The ONLY new-architecture files sanctioned to import legacy packages
(AGENTS.md §3.1 bridge 1): `voiceai.platform.talko_dialer` (real trunk dials)
and `voiceai.platform.simulation` (offline simulated calls). Everything the
service needs crosses this seam as plain data (`DialOutcome`); the legacy
runners persist into a private throwaway store owned here, never into a
shared backend — new-arch persistence lives in `voiceai.modules.voice`
`repository` alone, so no row is ever written twice.

Tagged for retirement: delete this module when the trunk protocol and the
simulated runner migrate out of `voiceai.platform` (strangler endgame); the
service contract (`DialOutcome`) survives unchanged.
"""

from __future__ import annotations

from typing import Any

from voiceai.common.tenancy import TenantContext, current_tenant
from voiceai.core.resilience import TaskRegistry
from voiceai.modules.executions.models import Execution, ExecutionStatus
from voiceai.modules.voice.models import PlacedCall
from voiceai.modules.voice.ports.outbound import DialOutcome, PartnerPreview
from voiceai.platform.models import new_id as _legacy_new_id
from voiceai.platform.simulation import (
    progress_simulated_call as _legacy_progress_simulated_call,
)
from voiceai.platform.simulation import (
    run_simulated_call as _legacy_run_simulated_call,
)
from voiceai.platform.store import MemoryStore as _LegacyMemoryStore
from voiceai.platform.talko_dialer import dial_via_talko as _legacy_dial_via_talko

__all__ = [
    "OutboundDialBridge",
    "dial_trunk_call",
    "fetch_partner_dids",
    "record_placed_execution",
    "run_simulated_call_inline",
    "start_simulated_call_background",
]


#: Retained background simulated-call tasks (AGENTS.md §5) behind the one
#: lifecycle primitive: entries drop themselves on completion (bounded by
#: concurrent work), failures log with their stack, and `aclose()` cancels the
#: living on shutdown. The legacy runner this mirrors never cancelled, so
#: process-lifetime retention stays fire-and-forget until the runtime cutover
#: wires the registry into lifespan shutdown.
_background_tasks = TaskRegistry()


async def dial_trunk_call(
    *,
    agent_id: str,
    to_number: str,
    from_number: str | None = None,
    talko_api_key: str | None = None,
    partner_id: str | None = None,
    talko_api_base_url: str | None = None,
    variables: dict[str, Any] | None = None,
) -> DialOutcome:
    """Place one real call through the Talko trunk via the legacy runner.

    All credentials arrive resolved (service already applied explicit >
    record > default precedence); this seam only forwards them. Never raises
    for trunk errors — refusals come back as `failed` outcomes, mirroring the
    legacy runner it wraps.

    Args:
        agent_id: Handling agent definition.
        to_number: Destination digits (validated upstream).
        from_number: Caller DID override, if any.
        talko_api_key: Partner key override, if any.
        partner_id: Partner account, forwarded for trunk correlation.
        talko_api_base_url: Service-base override, if any.
        variables: Per-contact data carried onto the execution.

    Returns:
        The dial outcome.
    """
    # NOTE(spec-0008): the legacy runner takes explicit key/DID/partner —
    # per-partner base URLs still activate in a future endgame step, so
    # talko_api_base_url is accepted (contract parity) but not forwarded.
    legacy_kwargs: dict[str, Any] = {
        "agent_id": agent_id,
        "to_number": to_number,
        "variables": dict(variables or {}),
    }
    if from_number:
        legacy_kwargs["from_number"] = from_number
    if talko_api_key:
        legacy_kwargs["talko_api_key"] = talko_api_key
    if partner_id:
        legacy_kwargs["partner_id"] = partner_id
    execution = await _legacy_dial_via_talko(_LegacyMemoryStore(), **legacy_kwargs)
    return DialOutcome(
        execution_id=execution.id or "",
        status=execution.status.value,
        summary=execution.summary,
        from_number=execution.from_number,
    )


async def run_simulated_call_inline(
    *,
    agent_id: str,
    to_number: str,
    from_number: str | None = None,
    variables: dict[str, Any] | None = None,
) -> DialOutcome:
    """Run one simulated call to completion inline (deterministic, offline).

    Args:
        agent_id: Handling agent definition.
        to_number: Destination digits (validated upstream).
        from_number: Caller DID override, if any.
        variables: Per-contact data carried onto the execution.

    Returns:
        The completed-call outcome.
    """
    execution = await _legacy_run_simulated_call(
        _LegacyMemoryStore(),
        agent_id=agent_id,
        to_number=to_number,
        from_number=from_number,
        variables=dict(variables or {}),
        delay_scale=0,
    )
    return DialOutcome(
        execution_id=execution.id or "",
        status=execution.status.value,
        summary=execution.summary,
        from_number=execution.from_number,
    )


async def start_simulated_call_background(
    *,
    agent_id: str,
    to_number: str,
    from_number: str | None = None,
    variables: dict[str, Any] | None = None,
    delay_scale: float = 0.5,
    tasks: TaskRegistry | None = None,
    tenant: TenantContext | None = None,
) -> DialOutcome:
    """Queue one simulated call and progress it in the background.

    Mirrors the legacy `/calls/simulate` shape: the caller gets the `queued`
    outcome immediately while progression runs retained (see module docstring).

    Args:
        agent_id: Handling agent definition.
        to_number: Destination digits (validated upstream).
        from_number: Caller DID override, if any.
        variables: Per-contact data carried onto the execution.
        delay_scale: Pacing scale for the background progression.
        tasks: Registry owning the progression task; the module-global one when
            `None` (quickstart/legacy callers outside container wiring).
        tenant: Explicit tenant for the progression task (spec 0026, M4);
            inherited ambient when `None`.

    Returns:
        The queued-call outcome (the progression updates the legacy row, and
        the service persists its own copy with the same id).
    """
    execution = Execution(
        id=_legacy_new_id("exec"),
        agent_id=agent_id,
        to_number=to_number,
        from_number=from_number,
        variables=dict(variables or {}),
    )
    store = _LegacyMemoryStore()
    await store.save_execution(execution)
    (tasks or _background_tasks).start(
        _legacy_progress_simulated_call(store, execution.id or "", delay_scale),
        name=f"simulated-call-{execution.id}",
        tenant=tenant,
    )
    return DialOutcome(
        execution_id=execution.id or "",
        status=execution.status.value,
        summary=execution.summary,
        from_number=execution.from_number,
    )


class OutboundDialBridge:
    """`OutboundDialPort` over this module's bridge functions (spec 0008).

    Stateless explicit binding so the container injects a typed object instead
    of a module; every method delegates verbatim (documented once, above).

    Args:
        tasks: Registry owning background progression tasks; the module-global
            one when `None` (callers outside container wiring).
    """

    def __init__(self, tasks: TaskRegistry | None = None) -> None:
        self._tasks = tasks

    async def dial_trunk_call(
        self,
        *,
        agent_id: str,
        to_number: str,
        from_number: str | None = None,
        talko_api_key: str | None = None,
        partner_id: str | None = None,
        talko_api_base_url: str | None = None,
        variables: dict[str, Any] | None = None,
    ) -> DialOutcome:
        """Place one real call through the Talko trunk; refusals are outcomes."""
        return await dial_trunk_call(
            agent_id=agent_id,
            to_number=to_number,
            from_number=from_number,
            talko_api_key=talko_api_key,
            partner_id=partner_id,
            talko_api_base_url=talko_api_base_url,
            variables=variables,
        )

    async def run_simulated_call_inline(
        self,
        *,
        agent_id: str,
        to_number: str,
        from_number: str | None = None,
        variables: dict[str, Any] | None = None,
    ) -> DialOutcome:
        """Run one simulated call to completion inline."""
        return await run_simulated_call_inline(
            agent_id=agent_id,
            to_number=to_number,
            from_number=from_number,
            variables=variables,
        )

    async def fetch_partner_dids(
        self,
        *,
        talko_api_key: str,
        talko_api_base_url: str,
        partner_id_hint: str | None = None,
    ) -> PartnerPreview:
        """Validate a partner key and fetch its DIDs (spec 0009)."""
        return await fetch_partner_dids(
            talko_api_key=talko_api_key,
            talko_api_base_url=talko_api_base_url,
            partner_id_hint=partner_id_hint,
        )

    async def start_simulated_call_background(
        self,
        *,
        agent_id: str,
        to_number: str,
        from_number: str | None = None,
        variables: dict[str, Any] | None = None,
        delay_scale: float = 0.5,
    ) -> DialOutcome:
        """Queue one simulated call; progression continues in the background.

        The caller's tenant binds explicitly (spec 0026, M4) — fail-loud
        outside a binding, since background tenant work without one is a
        wiring bug.
        """
        return await start_simulated_call_background(
            agent_id=agent_id,
            to_number=to_number,
            from_number=from_number,
            variables=variables,
            delay_scale=delay_scale,
            tasks=self._tasks,
            tenant=current_tenant(),
        )


async def fetch_partner_dids(
    *,
    talko_api_key: str,
    talko_api_base_url: str,
    partner_id_hint: str | None = None,
) -> PartnerPreview:
    """Validate a partner key and fetch its DIDs from talko's gRPC server (spec 0009, migrated off REST).

    Side-effect free: a bounded ListDids call, which returns only the key's
    own partner scope, plus — when a partner hint is known — the
    partner-scoped ListAiAgentDids call. AI-agent DIDs (agent_bot_id=0, e.g.
    917965263087 for partner 2) live ONLY in the latter; without this
    fallback preview/connect shows "No DIDs fetched yet" even though Talko
    has the DID. Nothing is persisted here; the service decides what to store.

    Args:
        talko_api_key: The partner secret (sent once as a request field;
            never logged — failures carry status codes, never the key).
        talko_api_base_url: Unused — kept for interface/call-site stability
            with stored per-partner-config records (same reason
            dial_trunk_call accepts it without forwarding it). The gRPC
            client resolves talko's address from Environment, not here.
        partner_id_hint: Explicit partner id (connect payload / refresh path).
            Authoritative when list-dids yields no partner_id.

    Returns:
        Partner id (derived from the first DID, else the hint) and
        digits-normalized DIDs, Mapped status first.

    Raises:
        PlaceCallError: The key is rejected (upstream UNAUTHENTICATED).
        DependencyUnavailableError: Transport failure or unexpected upstream
            error (retryable).
    """
    from voiceai.common.errors import DependencyUnavailableError
    from voiceai.grpc_client.client_services.partner_telephony_client import (
        get_talko_partner_telephony_client,
    )
    from voiceai.modules.voice import static_methods
    from voiceai.modules.voice.constants import TALKO_DIDS_PAGE_SIZE
    from voiceai.modules.voice.errors import PlaceCallError

    client = get_talko_partner_telephony_client()
    try:
        items = await client.list_dids(talko_api_key=talko_api_key, limit=TALKO_DIDS_PAGE_SIZE)
    except Exception as exc:
        raise DependencyUnavailableError(
            "Talko gRPC server unreachable during partner fetch.",
            details={"rpc": "ListDids"},
            cause=exc,
        ) from exc
    if items is None:
        raise PlaceCallError("Invalid Talko partner key.")

    if not partner_id_hint and talko_api_key.startswith("ck_live_"):
        # A console-issued key already says which partner it belongs to; without this the
        # partner-scoped AI-agent number lookup below is skipped and AI-agent numbers never show.
        partner_id_hint = await _console_key_partner(talko_api_key)

    ai_items: list[dict] = []
    # AI-agent pool fallback: needs explicit partner_id (RPC is partner-scoped,
    # no key check). Skip silently when unknown — the normal pool result
    # below still stands on its own.
    if partner_id_hint:
        try:
            ai_items = await client.list_ai_agent_dids(partner_id_hint)
        except Exception:
            ai_items = []

    # Merge AI-agent DIDs (dedupe by digits later via normalized sort).
    if ai_items:
        items = [*items, *ai_items]
    normalized: list[tuple[str, str]] = []
    for item in items:
        digits = static_methods.normalize_did_digits(item.get("did_number"))
        if digits:
            normalized.append((digits, str(item.get("status") or "")))
    normalized.sort(key=lambda pair: (0 if pair[1].lower() == "mapped" else 1, pair[0]))
    dids = [digits for digits, _ in normalized]
    partner_id: str | None = None
    for item in items:
        candidate = item.get("partner_id")
        if candidate:
            partner_id = str(candidate)
            break
    if partner_id is None and partner_id_hint and dids:
        partner_id = str(partner_id_hint)
    return PartnerPreview(partner_id=partner_id, dids=dids)


async def record_placed_execution(
    store: Any,  # why: the platform store seam is duck-typed (bridge or legacy MemoryStore)
    *,
    placed: PlacedCall,
) -> None:
    """Mirror one placed-call row into the platform executions family.

    Placed rows persist in the module `executions` collection, but the
    executions HTTP surface reads `platform_executions` — without this mirror
    a placed dial 404s on its own detail route. Same execution id, different
    collection (never written twice to one). Raises on persistence failure;
    the service converts that to the legacy skipped-record warning so a
    logging failure never fails an already-placed dial.

    Args:
        store: The platform store (has `save_execution`).
        placed: The persisted placed-call row (execution id, agent, numbers,
            status string, variables).
    """
    try:
        status = ExecutionStatus(placed.status)
    except ValueError:
        status = ExecutionStatus.QUEUED
    await store.save_execution(
        Execution(
            id=placed.execution_id,
            agent_id=placed.agent_id,
            direction="outbound",
            to_number=placed.to_number or "unknown",
            from_number=placed.from_number,
            status=status,
            variables=dict(placed.variables or {}),
        )
    )


async def _console_key_partner(key: str) -> str | None:
    """The console partner a central key belongs to, or None (never raises: it only enriches the lookup)."""
    try:
        from voiceai.modules.auth.adapters.console_grpc import get_api_key_service_client

        details = await get_api_key_service_client().validate_api_key(key)
    except Exception:
        return None
    return (details or {}).get("partner_id") or None
