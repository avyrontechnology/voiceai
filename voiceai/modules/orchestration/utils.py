"""Orchestration impure utilities: id minting and clock-stamped rows (AGENTS.md rule 1g).

Effectful (id/clock reads) shaping the service orchestrates; pure row/schema
transforms live in `static_methods.py`.
"""

from __future__ import annotations

from voiceai.common.ids import new_id
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute


def new_route(
    parent_agent_id: str, child_agent_id: str, routing_description_override: str | None
) -> AgentRoute:
    """Mint a fresh `AgentRoute` (id assigned here, not by the repository).

    Args:
        parent_agent_id: The delegating agent.
        child_agent_id: The agent delegated to.
        routing_description_override: Optional operator-written description.

    Returns:
        An unsaved `AgentRoute` with a fresh natural-key id.
    """
    return AgentRoute(
        route_id=new_id(C.AGENT_ROUTE_ID_PREFIX),
        parent_agent_id=parent_agent_id,
        child_agent_id=child_agent_id,
        routing_description_override=routing_description_override,
    )


def new_invocation_log(
    *,
    session_id: str,
    parent_agent_id: str,
    sub_agent_id: str,
    status: str,
    duration_ms: int,
    findings_summary: str | None,
) -> AgentInvocationLog:
    """Mint a fresh, write-only `AgentInvocationLog` row.

    Args:
        session_id: The parent turn's session/call id, for correlation.
        parent_agent_id: The delegating agent.
        sub_agent_id: The delegated-to agent.
        status: `"success"` / `"failed"` / `"incomplete"`.
        duration_ms: Wall-clock time the sub-agent run took.
        findings_summary: A short, already-truncated summary (never a full
            transcript — see `models.py::AgentInvocationLog`).

    Returns:
        An unsaved `AgentInvocationLog` with a fresh natural-key id.
    """
    return AgentInvocationLog(
        log_id=new_id(C.INVOCATION_LOG_ID_PREFIX),
        session_id=session_id,
        event_type=C.EVENT_TYPE_INVOKE,
        parent_agent_id=parent_agent_id,
        sub_agent_id=sub_agent_id,
        status=status,
        execution_mode=C.EXECUTION_MODE_SEQUENTIAL,
        duration_ms=duration_ms,
        findings_summary=findings_summary,
    )
