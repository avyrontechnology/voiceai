"""Every literal the orchestration module uses (AGENTS.md rule 1a)."""

from __future__ import annotations

from typing import Final

#: Module name for the logger, router tags and registry entry.
MODULE_NAME: Final[str] = "orchestration"

#: Router tag for the agent-routes endpoints.
ORCHESTRATION_TAG: Final[str] = "orchestration"

#: Route paths (mounted under the API prefix by the app factory).
AGENT_ROUTES_PATH: Final[str] = "/agents/{agent_id}/routes"
AGENT_ROUTE_ITEM_PATH: Final[str] = "/agents/{agent_id}/routes/{route_id}"

#: Scopes (local copy — cross-module literal-constant imports are banned;
#: see `modules/lead_lists/constants.py` for the precedent).
SCOPE_PLATFORM_READ: Final[str] = "platform:read"
SCOPE_PLATFORM_WRITE: Final[str] = "platform:write"
SCOPE_REQUIRED_TEMPLATE: Final[str] = "Requires {scope} scope"

#: Local copy of the auth header name (same reasoning as the scopes above).
AUTHORIZATION_HEADER: Final[str] = "authorization"

#: Natural-key id prefixes (`new_id(...)`).
AGENT_ROUTE_ID_PREFIX: Final[str] = "route"
INVOCATION_LOG_ID_PREFIX: Final[str] = "inv"

#: Document fields the repository filters on (code constants, never literals inline).
PARENT_AGENT_ID_FIELD: Final[str] = "parent_agent_id"
CHILD_AGENT_ID_FIELD: Final[str] = "child_agent_id"

#: Canonical tool id the delegate-to-agent tool is dispatched under. Never a
#: real `ToolDefinition` row (its schema is dynamic per parent agent's own
#: routes) — `tools/executor.py` redeclares this literal locally (the same
#: cross-module-constant ban the scopes above follow) to recognize it before
#: falling into the generic row-lookup path.
DELEGATE_TOOL_ID: Final[str] = "orchestration:delegate_to_agent"
DELEGATE_TOOL_NAME: Final[str] = "delegate_to_agent"
DELEGATE_ARG_TARGET: Final[str] = "target_agent_id"
DELEGATE_ARG_TASK: Final[str] = "task_instruction"

#: Hard two-tier limit (spec/plan): a sub-agent can call any tool the parent
#: could, except delegation itself — nested delegation is refused, not run.
NESTED_DELEGATION_MESSAGE: Final[str] = "Nested delegation is not allowed — a sub-agent cannot delegate further."

#: Sequential only for v1 (no `parallel` execution mode).
EXECUTION_MODE_SEQUENTIAL: Final[str] = "sequential"

#: `AgentInvocationLog.status` values.
STATUS_SUCCESS: Final[str] = "success"
STATUS_FAILED: Final[str] = "failed"
STATUS_INCOMPLETE: Final[str] = "incomplete"

#: `AgentInvocationLog.event_type` — v1 only ever logs one kind of event.
EVENT_TYPE_INVOKE: Final[str] = "invoke"

#: Bounded sub-agent run budget (wall clock) and tool-call loop cap, so a
#: runaway delegation can never hang the parent turn indefinitely.
SUB_AGENT_TIMEOUT_SECONDS: Final[float] = 30.0
MAX_TOOL_LOOP_ITERATIONS: Final[int] = 4

#: Findings are summarized, not stored verbatim, in the audit log — this is
#: an audit trail of *that a delegation happened*, not a transcript store.
FINDINGS_SUMMARY_MAX_CHARS: Final[int] = 500

#: Client-visible messages (identifiers only, never secrets or exception text).
ROUTE_UNKNOWN_MESSAGE: Final[str] = "Agent route not found"
ROUTE_SELF_REFERENCE_MESSAGE: Final[str] = "An agent cannot route to itself"
ROUTE_ALREADY_EXISTS_MESSAGE: Final[str] = "A route to this child agent already exists for this parent"
UNKNOWN_SUB_AGENT_MESSAGE: Final[str] = "Unknown or inactive sub-agent route"
SUB_AGENT_NOT_FOUND_MESSAGE: Final[str] = "Sub-agent could not be loaded"

#: Delete response shape (mirrors `modules/tools/constants.py`'s precedent).
STATE_KEY: Final[str] = "state"
STATE_DELETED: Final[str] = "deleted"
