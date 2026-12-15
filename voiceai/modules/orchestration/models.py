"""Persisted orchestration rows: declared routes, plus an audit-only invocation log (Feature 5).

Mongo-native by design (no Postgres anywhere in this codebase, same decision
as `lead_lists`): the per-tenant `(parent_agent_id, child_agent_id)`
uniqueness a Postgres design would enforce via a compound unique index is
instead a check-then-insert at the service layer, same precedent as
`lead_lists`' CSV dedup.
"""

from __future__ import annotations

from pydantic import Field

from voiceai.database.base import BaseFields
from voiceai.modules.orchestration.constants import EXECUTION_MODE_SEQUENTIAL, STATUS_SUCCESS

__all__ = ["AgentInvocationLog", "AgentRoute"]


class AgentRoute(BaseFields):
    """One declared parent -> child delegation route.

    Attributes:
        route_id: Natural key, also pinned as `id` by the repository.
        parent_agent_id: The agent whose turns may delegate through this route.
        child_agent_id: The agent delegated to. Resolved only within this
            route's own tenant — never a cross-tenant id.
        routing_description_override: Optional operator-written description
            shown to the parent's LLM in place of the child agent's own
            description, when one is set.
        is_active: Whether this route is currently usable. An agent with
            zero *active* routes gets no `delegate_to_agent` tool at all —
            this is the per-agent half of Feature 5's two-gate rollout (the
            other half is `Environment.orchestration_enabled`).
        priority: Display/ordering hint only; v1 has no routing logic that
            reads this (sequential, single-call delegation).
    """

    route_id: str = Field(..., min_length=1)
    parent_agent_id: str = Field(..., min_length=1)
    child_agent_id: str = Field(..., min_length=1)
    routing_description_override: str | None = None
    is_active: bool = True
    priority: int = 0


class AgentInvocationLog(BaseFields):
    """One audit row: a delegation that actually ran (write-only, never user-facing).

    Attributes:
        log_id: Natural key, also pinned as `id` by the repository.
        session_id: The parent turn's session/call id, for correlation.
        event_type: Always `"invoke"` in v1 (no other event kinds exist yet).
        parent_agent_id: The delegating agent.
        sub_agent_id: The delegated-to agent.
        status: `"success"` / `"failed"` / `"incomplete"` (timed out).
        execution_mode: Always `"sequential"` in v1 (no `parallel` option).
        duration_ms: Wall-clock time the sub-agent run took.
        findings_summary: A short, truncated summary of the sub-agent's
            answer — audit trail that a delegation happened and roughly what
            it returned, never a full transcript (this is not a chat-session
            store; `ChatSession`/`CampaignLead`-style full content storage
            is deliberately out of scope here).
    """

    log_id: str = Field(..., min_length=1)
    session_id: str = Field(..., min_length=1)
    event_type: str = Field(..., min_length=1)
    parent_agent_id: str = Field(..., min_length=1)
    sub_agent_id: str = Field(..., min_length=1)
    status: str = STATUS_SUCCESS
    execution_mode: str = EXECUTION_MODE_SEQUENTIAL
    duration_ms: int = 0
    findings_summary: str | None = None
