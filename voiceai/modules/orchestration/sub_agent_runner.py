"""Runs one sub-agent's own tool-calling loop in isolation (Feature 5).

Mirrors `chat/service.py::ChatService._stream_reply`'s loop shape (the same
stream-tokens / collect-tool-calls / execute / feed-back cycle), but
un-persisted — no `ChatSession`, no SSE, nothing watching it live — and
bounded (`SUB_AGENT_TIMEOUT_SECONDS`, `MAX_TOOL_LOOP_ITERATIONS`) so a
runaway delegation can never hang the parent turn.

No concrete collaborator imports (AGENTS.md §3.1): the LLM stream, tools
catalog, tool executor and agent-definitions ports are all local Protocols,
structurally satisfied by whatever the container wires in — the same shape
`chat/service.py::ChatService` itself uses for its own
`ChatStreamPort`/`ChatToolsCatalogPort`/`ChatToolExecutorPort`. The one
exception is the three pure, agent-config-reading free functions below,
reused from `chat`'s own sanctioned `__all__` surface (see
`chat/__init__.py`'s docstring) rather than forked into a second copy.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from voiceai.common.logger import get_logger
from voiceai.modules.chat import build_system_text, extract_chat_model, extract_tool_refs
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.service import OrchestrationService
from voiceai.modules.orchestration.static_methods import truncate_findings

__all__ = ["SubAgentResult", "SubAgentRunner"]

logger: logging.Logger = get_logger(C.MODULE_NAME)


@runtime_checkable
class OrchestrationStreamPort(Protocol):
    """Streaming tool-calling completion — structurally `chat.adapters.llm.stream_chat_turn`."""

    def __call__(
        self,
        messages: list[dict[str, Any]],  # why: the LLM wire seam is free-form message dicts
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream one turn's tokens, then at most one `tool_calls` event."""
        ...


class OrchestrationToolsCatalogPort(Protocol):
    """Resolves an agent's tool refs into LLM function schemas — structurally `ChatToolsCatalog`."""

    async def schemas_for_refs(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        """Build this turn's OpenAI function-calling schemas."""
        ...


class OrchestrationToolExecutorPort(Protocol):
    """What the sub-agent calls to run a tool, guarded and audit-logged — structurally `ToolExecutor`."""

    async def execute_tool(
        self,
        *,
        tool_id: str,
        arguments: dict[str, Any],  # why: call arguments are free-form JSON
        agent_snapshot: Any,
        tenant: str,
    ) -> Any:
        """Execute one guarded tool call.

        Raises:
            AppError: A refusal (unknown/deny/schema/SSRF) — client-safe message.
        """
        ...


class OrchestrationDefinitionsPort(Protocol):
    """Resolves an agent's raw config — structurally the same port `ChatService` takes."""

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        """Return the stored config, or `None` for an unknown/foreign agent."""
        ...


@dataclass(frozen=True)
class _AgentSnapshot:
    """The sub-agent as `ToolExecutor` needs to see it (allowlist principal + refs)."""

    agent_id: str
    tool_refs: Sequence[str]


@dataclass(frozen=True)
class SubAgentResult:
    """What a delegation run answers the parent's tool call with.

    Attributes:
        findings: The sub-agent's final answer text (empty on failure).
        status: `"success"` / `"failed"` / `"incomplete"` (timed out or
            tool-loop budget exhausted).
        duration_ms: Wall-clock time the run took.
    """

    findings: str
    status: str
    duration_ms: int = 0


@dataclass
class _RunState:
    """Mutable accumulator for one `run()` call (keeps `run`'s body flat)."""

    messages: list[dict[str, Any]] = field(default_factory=list)
    findings: str = ""
    status: str = C.STATUS_SUCCESS


class SubAgentRunner:
    """Executes a delegated task against a target agent's own config, isolated from the parent.

    Args:
        definitions: Resolves a target agent's raw config (`None` fails
            every run closed — never silently no-ops).
        stream: The streaming completion runner (container wires the same
            `stream_chat_turn` instance `chat_service` uses).
        tools_catalog: Resolves the sub-agent's own tool refs into schemas.
        tool_executor: Runs the sub-agent's own requested tool calls —
            the SAME guarded, audit-logged `ToolExecutor` the parent turn
            uses (never a second, unguarded path).
        orchestration: Validates `target_agent_id` against the parent's own
            active routes, and records the audit row once the run ends.
        tenant_id: The ambient request tenant, stamped on the sub-agent's
            own tool-execution audit rows (the executor's repositories are
            already tenant-scoped at construction; this is for the audit
            log entry only, mirroring `execute_tool`'s own `tenant` param).
    """

    def __init__(
        self,
        *,
        definitions: OrchestrationDefinitionsPort | None,
        stream: OrchestrationStreamPort | None,
        tools_catalog: OrchestrationToolsCatalogPort | None,
        tool_executor: OrchestrationToolExecutorPort,
        orchestration: OrchestrationService,
        tenant_id: str,
    ) -> None:
        self._definitions = definitions
        self._stream = stream
        self._tools_catalog = tools_catalog
        self._tool_executor = tool_executor
        self._orchestration = orchestration
        self._tenant_id = tenant_id

    async def run(
        self,
        *,
        parent_agent_id: str,
        target_agent_id: str,
        task_instruction: str,
        session_id: str,
    ) -> SubAgentResult:
        """Run one delegated task to completion (or timeout/budget exhaustion).

        Validates `target_agent_id` is one of `parent_agent_id`'s own active
        routes before doing anything else — a secret or tool_ref leaking
        onto an agent with no routes still can't delegate anywhere, and a
        parent can never be made to delegate to an agent it wasn't
        explicitly routed to, however the call arrived.
        """
        started = time.monotonic()
        result = await self._run_guarded(parent_agent_id, target_agent_id, task_instruction)
        duration_ms = int((time.monotonic() - started) * 1000)
        final = SubAgentResult(findings=result.findings, status=result.status, duration_ms=duration_ms)
        await self._orchestration.record_invocation(
            session_id=session_id,
            parent_agent_id=parent_agent_id,
            sub_agent_id=target_agent_id,
            status=final.status,
            duration_ms=duration_ms,
            findings_summary=truncate_findings(final.findings),
        )
        return final

    async def _run_guarded(self, parent_agent_id: str, target_agent_id: str, task_instruction: str) -> SubAgentResult:
        routes = await self._orchestration.active_routes_for(parent_agent_id)
        if not any(route.child_agent_id == target_agent_id for route in routes):
            logger.warning("delegation refused: not an active route parent=%s target=%s", parent_agent_id, target_agent_id)
            return SubAgentResult(findings="", status=C.STATUS_FAILED)
        if self._definitions is None:
            logger.warning("delegation refused: definitions port unwired")
            return SubAgentResult(findings="", status=C.STATUS_FAILED)
        config = await self._definitions.get_agent(target_agent_id)
        if config is None:
            logger.warning("delegation refused: sub-agent config missing target=%s", target_agent_id)
            return SubAgentResult(findings="", status=C.STATUS_FAILED)
        return await self._loop(target_agent_id, config, task_instruction)

    async def _loop(self, agent_id: str, config: dict[str, Any], task_instruction: str) -> SubAgentResult:
        tool_refs = [ref for ref in extract_tool_refs(config) if ref != C.DELEGATE_TOOL_ID]
        model = extract_chat_model(config)
        system_text = build_system_text(config) + C.NESTED_DELEGATION_MESSAGE
        snapshot = _AgentSnapshot(agent_id=agent_id, tool_refs=tool_refs)
        tools = await self._tool_schemas(tool_refs)
        state = _RunState(messages=[{"role": "user", "content": task_instruction}])

        for _ in range(C.MAX_TOOL_LOOP_ITERATIONS):
            llm_messages = [{"role": "system", "content": system_text}, *state.messages]
            try:
                answer_text, raw_tool_calls = await self._run_completion(llm_messages, tools, model)
            except Exception:  # noqa: BLE001 - a sub-agent failure must not propagate into the parent turn
                logger.warning("delegation failed: completion error agent=%s", agent_id, exc_info=True)
                state.status = C.STATUS_FAILED
                break
            if not raw_tool_calls:
                state.findings = answer_text
                break
            state.messages.append(
                {
                    "role": "assistant",
                    "content": answer_text or None,
                    "tool_calls": [
                        {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"]}}
                        for call in raw_tool_calls
                    ],
                }
            )
            await self._execute_turn_tools(raw_tool_calls, snapshot, state)
        else:
            state.status = C.STATUS_INCOMPLETE
        return SubAgentResult(findings=state.findings, status=state.status)

    async def _execute_turn_tools(
        self, raw_tool_calls: list[dict[str, Any]], snapshot: _AgentSnapshot, state: _RunState
    ) -> None:
        for call in raw_tool_calls:
            content = await self._run_tool(call, snapshot)
            state.messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})

    async def _run_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], model: str | None
    ) -> tuple[str, list[dict[str, Any]]]:
        if self._stream is None:
            raise RuntimeError("Sub-agent completion runner is not wired.")
        answer_text, raw_tool_calls = "", []
        async for event in self._stream(messages, tools or None, model):
            if event["type"] == "token":
                answer_text += event["text"]
            elif event["type"] == "tool_calls":
                raw_tool_calls = event["calls"]
        return answer_text, raw_tool_calls

    async def _tool_schemas(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        if not tool_refs or self._tools_catalog is None:
            return []
        return await self._tools_catalog.schemas_for_refs(tool_refs)

    async def _run_tool(self, call: dict[str, Any], snapshot: _AgentSnapshot) -> str:
        """Execute one sub-agent tool call, refusing nested delegation outright (hard two-tier limit)."""
        if call["name"] == C.DELEGATE_TOOL_NAME:
            return C.NESTED_DELEGATION_MESSAGE
        try:
            result = await self._tool_executor.execute_tool(
                tool_id=call["name"],
                arguments=call["arguments"],
                agent_snapshot=snapshot,
                tenant=self._tenant_id,
            )
        except Exception as exc:  # noqa: BLE001 - a refused/failed sub-tool must not abort the whole delegation
            return f"Tool call failed: {exc}"
        if getattr(result, "success", False):
            return str(getattr(result, "data", ""))
        return f"Tool call failed: {getattr(result, 'result_summary', '')}"
