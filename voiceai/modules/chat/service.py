"""Chat runtime: turn-by-turn text conversations over persisted sessions (spec 0038).

All business logic, no HTTP types. The repository serves the tenant-scoped
session view the container binds per request; agent resolution goes through
the scoped definitions port (unknown-or-foreign reads as missing — no oracle).

Phase D (tool-calling parity with voice, real token streaming): a turn now
loops through the model — stream tokens, and when the model asks to call a
tool, execute it through the injected `ToolExecutorPort` (the same guarded,
allowlisted, audit-logged path the tools module's MCP route uses) and feed
the result back for another pass — until the model answers with text and no
further calls, or the loop budget runs out.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voiceai.common.errors import AppError
from voiceai.common.ids import new_secure_id
from voiceai.common.logger import get_logger
from voiceai.modules.chat import constants as C
from voiceai.modules.chat.errors import ChatChannelError, ChatError, ChatInvalidError, ChatNotFoundError
from voiceai.modules.chat.exceptions import ensure_agent_found, ensure_session_found
from voiceai.modules.chat.models import ChatSession, ChatToolCall
from voiceai.modules.chat.repository import ChatSessionsRepository
from voiceai.modules.chat.static_methods import (
    build_system_text,
    cap_messages,
    extract_chat_model,
    extract_tool_refs,
    to_llm_messages,
)
from voiceai.modules.chat.utils import build_history_window, new_chat_message
from voiceai.modules.orchestration import DELEGATE_TOOL_ID, build_delegate_tool_schema, build_delegation_prompt_addendum

__all__ = ["ChatService", "ChatOrchestrationPort", "ChatStreamPort", "ChatToolExecutorPort", "ChatToolsCatalogPort"]

logger: logging.Logger = get_logger(C.MODULE_NAME)


@runtime_checkable
class ChatStreamPort(Protocol):
    """Streaming tool-calling completion (spec 0038, Phase D).

    The container wires `voiceai.modules.chat.adapters.llm.stream_chat_turn`
    here; it satisfies this protocol structurally, so the service never
    imports the LLM stack (AGENTS.md §3.1).
    """

    def __call__(
        self,
        messages: list[dict[str, Any]],  # why: the LLM wire seam is free-form message dicts
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream one turn's tokens, then at most one `tool_calls` event.

        Args:
            messages: System prompt first, then the trailing history window.
            tools: This turn's OpenAI function-calling schemas, or `None`.
            model: Provider model id, or `None` for the runner default.

        Returns:
            An async iterator of `{"type": "token", "text": ...}` /
            `{"type": "tool_calls", "calls": [...]}` events.
        """
        ...


class ChatToolsCatalogPort(Protocol):
    """Resolves an agent's tool refs into LLM function schemas (spec 0038, Phase D)."""

    async def schemas_for_refs(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        """Build this turn's OpenAI function-calling schemas.

        Args:
            tool_refs: Canonical tool ids attached to the agent.

        Returns:
            One schema per ref that still resolves.
        """
        ...


class ChatToolExecutorPort(Protocol):
    """What chat calls to run a tool call, guarded and audit-logged (spec 0056/0038).

    Mirrors `voice/adapters/tools_port.py::ToolExecutorPort` structurally —
    `voiceai.modules.tools.ToolExecutor.execute_tool` satisfies it without
    either side importing the other's module internals.
    """

    async def execute_tool(
        self,
        *,
        tool_id: str,
        arguments: dict[str, Any],  # why: call arguments are free-form JSON
        agent_snapshot: Any,
        tenant: str,
        session_id: str | None = None,
    ) -> Any:
        """Execute one guarded tool call.

        Args:
            session_id: This turn's session, read only for `delegate_to_agent`
                calls (Feature 5) — every other tool ignores it.

        Raises:
            AppError: A refusal (unknown/deny/schema/SSRF) — client-safe message.
        """
        ...


class ChatOrchestrationPort(Protocol):
    """Resolves a parent agent's active delegation routes (Feature 5).

    The container wires `OrchestrationService.active_routes_for` here;
    chat never imports the orchestration module's internals beyond its
    sanctioned `__all__` surface (`DELEGATE_TOOL_ID` and the two pure
    schema/prompt builders), and this Protocol only exists so a turn can
    ask "does this agent have any routes" without a concrete dependency.
    """

    async def active_routes_for(self, parent_agent_id: str) -> list[Any]:
        """Return the agent's active routes, or an empty list when none/unwired."""
        ...


@dataclass(frozen=True)
class _AgentSnapshot:
    """The owning agent as `ToolExecutor` needs to see it (allowlist principal + refs)."""

    agent_id: str
    tool_refs: Sequence[str]


class ChatService:
    """Serve text-in/text-out, tool-calling conversations for chat-channel agents.

    Args:
        repository: The `chat_sessions` collection (tenant-scoped view — the
            container binds the request tenant, never the caller).
        definitions: The agents definition port for resolution and channel
            gating, or `None` — unwired compositions fail closed (404).
        stream: The streaming completion runner (container wires
            `stream_chat_turn`; tests inject fakes).
        tools_catalog: Resolves tool refs into LLM schemas, or `None` — a
            `None` catalog means every turn completes with no tools offered.
        tool_executor: Runs a requested tool call, or `None` — a `None`
            executor answers every call attempt as a failure (never silently
            dropped, so the model sees why nothing happened).
        orchestration: Resolves active delegation routes, or `None` — a
            `None` port means no turn ever sees a `delegate_to_agent` tool,
            regardless of `orchestration_enabled`.
        orchestration_enabled: The global kill switch
            (`Environment.orchestration_enabled`, Feature 5). `False`
            (default) keeps delegation dark even for an agent with active
            routes — both gates must be open (see `orchestration/README.md`).
    """

    def __init__(
        self,
        repository: ChatSessionsRepository,
        definitions: Any | None = None,  # why: AgentDefinitionPort without a cross-module import
        stream: ChatStreamPort | None = None,
        tools_catalog: ChatToolsCatalogPort | None = None,
        tool_executor: ChatToolExecutorPort | None = None,
        orchestration: ChatOrchestrationPort | None = None,
        orchestration_enabled: bool = False,
    ) -> None:
        self._repository = repository
        self._definitions = definitions
        self._stream = stream
        self._tools_catalog = tools_catalog
        self._tool_executor = tool_executor
        self._orchestration = orchestration
        self._orchestration_enabled = orchestration_enabled

    async def post_message(
        self,
        session_id: str | None,
        agent_id: str,
        tenant_id: str,
        user_id: str | None,
        email: str | None,
        content: str,
    ) -> tuple[str, AsyncIterator[dict[str, Any]]]:
        """Append one user turn and return the session id plus its reply stream.

        Load-or-create: a `None` session id mints a fresh session; a given id
        must resolve in this tenant AND belong to the addressed agent, else
        the no-oracle 404 (confused-deputy guard, spec 0038). Everything that
        can still become a clean HTTP error happens here, before the
        controller opens the SSE response — once streaming starts, a failure
        can only become an `error` frame (spec 0038 Phase D).

        Args:
            session_id: Resume key, or `None` to start a session.
            agent_id: The addressed agent.
            tenant_id: Request tenant (isolation is enforced by the scoped
                store; stamped explicitly here so the intent is visible).
            user_id: Acting user for the audit fields, when known.
            email: Caller email, carried for audit symmetry — never persisted.
            content: The user turn text.

        Returns:
            `(session_id, reply_stream)` — the stream yields typed events
            (see `_stream_reply`) and persists the full turn once exhausted.

        Raises:
            ChatNotFoundError: Unknown/foreign agent, or session missing or
                owned by another agent.
            ChatChannelError: The agent exists but serves no chat channel.
            ChatInvalidError: The turn text is whitespace-only (no store
                write, no LLM call).
            pydantic.ValidationError: The turn text is empty (rejected at the
                model boundary before any store or LLM work).
        """
        config = await self._resolve_agent(agent_id)
        self._ensure_chat_channel(config, agent_id)
        user_turn = new_chat_message(C.ROLE_USER, content)
        text = user_turn.content.strip()
        if not text:
            raise ChatInvalidError(
                C.BLANK_CONTENT_MESSAGE,
                details={"agent_id": agent_id},
            )
        session = await self._load_or_create_session(session_id, agent_id, tenant_id, user_id)
        session.messages.append(user_turn.model_copy(update={"content": text}))
        session.touch(user_id)
        session = await self._repository.save_session(session)
        logger.info("chat turn started agent=%s session=%s", agent_id, session.session_id)
        tool_refs = extract_tool_refs(config)
        model = extract_chat_model(config)
        system_text = build_system_text(config)
        snapshot_tool_refs, delegate_schema = tool_refs, None
        if self._orchestration is not None and self._orchestration_enabled:
            routes = await self._orchestration.active_routes_for(agent_id)
            if routes:
                delegate_schema = build_delegate_tool_schema(routes)
                system_text += build_delegation_prompt_addendum(routes)
                snapshot_tool_refs = [*tool_refs, DELEGATE_TOOL_ID]
        return session.session_id, self._stream_reply(
            session, system_text, tenant_id, user_id, tool_refs, model, snapshot_tool_refs, delegate_schema
        )

    async def get_history(self, agent_id: str, tenant_id: str) -> list[ChatSession]:
        """List this tenant's sessions for one agent, oldest first, bounded.

        Tenant isolation is enforced by the scoped store bound at
        construction; `tenant_id` is carried so the controller's audit trail
        names the boundary every list crossed.

        Args:
            agent_id: The agent whose histories to list.
            tenant_id: Request tenant, for audit symmetry.

        Returns:
            The tenant's sessions for the agent (empty when none — unknown
            agents list as empty, never 404, so ids cannot be probed here).
        """
        logger.info("chat history agent=%s tenant=%s", agent_id, tenant_id)
        return list(await self._repository.list_sessions(agent_id))

    async def _stream_reply(
        self,
        session: ChatSession,
        system_text: str,
        tenant_id: str,
        user_id: str | None,
        tool_refs: list[str],
        model: str | None,
        snapshot_tool_refs: list[str] | None = None,
        delegate_schema: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Run the tool-calling loop, yielding typed SSE-ready events, then persist.

        Args:
            session: The session with the user's turn already appended+saved.
            system_text: The system prompt heading every completion call.
            tenant_id: Acting tenant (stamped on every tool-execution audit row).
            user_id: Acting user, for the final save's audit fields.
            tool_refs: The agent's attached tool ids (possibly empty) — used
                to resolve the real tool schemas (never includes the
                synthetic delegate ref, so it never triggers an
                "unresolvable ref" warning in `_tool_schemas`).
            model: Provider model id, or `None` for the runner default.
            snapshot_tool_refs: `tool_refs` plus `DELEGATE_TOOL_ID` when this
                turn has active routes, or `None` to reuse `tool_refs`
                unchanged (Feature 5) — the allowlist `ToolExecutor` checks
                a delegate call against.
            delegate_schema: The `delegate_to_agent` function schema for
                this turn, or `None` when no routes are active.

        Yields:
            `token` events as text streams in; `tool_call`/`tool_result` events
            around each guarded execution; one terminal `done`, or `error` in
            its place when the runner fails or the loop budget runs out.
        """
        agent_snapshot = _AgentSnapshot(agent_id=session.agent_id, tool_refs=snapshot_tool_refs or tool_refs)
        tools = await self._tool_schemas(tool_refs)
        if delegate_schema is not None:
            tools = [*tools, delegate_schema]
        exhausted = False
        try:
            for _ in range(C.MAX_TOOL_LOOP_ITERATIONS):
                windowed = build_history_window(session.messages, C.HISTORY_WINDOW)
                llm_messages = to_llm_messages(windowed, system_text)
                answer_text, raw_tool_calls = "", []
                async for event in self._run_completion(llm_messages, tools, model):
                    if event["type"] == "token":
                        answer_text += event["text"]
                        yield {"type": C.SSE_EVENT_TOKEN, "text": event["text"]}
                    elif event["type"] == "tool_calls":
                        raw_tool_calls = event["calls"]
                if not raw_tool_calls:
                    session.messages.append(new_chat_message(C.ROLE_ASSISTANT, answer_text))
                    break
                session.messages.append(
                    new_chat_message(
                        C.ROLE_ASSISTANT,
                        answer_text,
                        tool_calls=[
                            ChatToolCall(id=call["id"], tool_id=call["name"], arguments=call["arguments"])
                            for call in raw_tool_calls
                        ],
                    )
                )
                for call in raw_tool_calls:
                    yield {"type": C.SSE_EVENT_TOOL_CALL, "tool_id": call["name"], "call_id": call["id"]}
                    content, success, summary = await self._run_tool(
                        call, agent_snapshot, tenant_id, session.session_id
                    )
                    session.messages.append(new_chat_message(C.ROLE_TOOL, content, tool_call_id=call["id"]))
                    yield {
                        "type": C.SSE_EVENT_TOOL_RESULT,
                        "tool_id": call["name"],
                        "call_id": call["id"],
                        "success": success,
                        "summary": summary,
                    }
            else:
                exhausted = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — opaque to the client, logged with the stack
            err = ChatError(C.COMPLETION_FAILED_MESSAGE, cause=exc)
            logger.error("chat stream failed error_id=%s", err.error_id, exc_info=exc)
            yield {"type": C.SSE_EVENT_ERROR, "message": err.message, "error_id": err.error_id}
        finally:
            session.messages = cap_messages(session.messages, C.MAX_HISTORY)
            session.touch(user_id)
            stored = await self._repository.save_session(session)
            logger.info("chat turn ended agent=%s session=%s turns=%d", session.agent_id, stored.session_id, len(stored.messages))
        if exhausted:
            yield {"type": C.SSE_EVENT_ERROR, "message": "Tool-call budget exhausted for this turn."}
        yield {"type": C.SSE_EVENT_DONE}

    async def _run_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], model: str | None
    ) -> AsyncIterator[dict[str, Any]]:
        """Run one bounded completion turn through the injected streaming runner.

        Raises:
            ChatError: The runner is unwired.
        """
        runner = self._stream
        if runner is None:
            raise ChatError(C.COMPLETION_UNWIRED_MESSAGE)
        async for event in runner(messages, tools or None, model):
            yield event

    async def _tool_schemas(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        """Resolve this turn's tool schemas, or none when unwired/no refs attached."""
        if not tool_refs or self._tools_catalog is None:
            return []
        return await self._tools_catalog.schemas_for_refs(tool_refs)

    async def _run_tool(
        self, call: dict[str, Any], agent_snapshot: _AgentSnapshot, tenant_id: str, session_id: str
    ) -> tuple[str, bool, str]:
        """Execute one requested call, guarded, and shape its result for the model.

        Args:
            session_id: This turn's session — `ToolExecutor` only reads it
                for `delegate_to_agent` calls (correlating the invocation
                audit row to the parent turn); every other tool ignores it.

        Returns:
            `(content_for_the_model, success, summary_for_the_client)`. A
            refusal or an unwired executor answers `success=False` with a
            client-safe reason — the model sees why nothing happened instead
            of a silently missing turn.
        """
        if self._tool_executor is None:
            reason = "Tool execution is not available."
            return reason, False, reason
        try:
            result = await self._tool_executor.execute_tool(
                tool_id=call["name"],
                arguments=call["arguments"],
                agent_snapshot=agent_snapshot,
                tenant=tenant_id,
                session_id=session_id,
            )
        except AppError as exc:
            return f"Tool call refused: {exc.message}", False, exc.message
        if result.success:
            return json.dumps(result.data), True, result.result_summary
        return f"Tool call failed: {result.result_summary}", False, result.result_summary

    async def _resolve_agent(
        self,
        agent_id: str,
    ) -> dict[str, Any]:  # why: the engine seam is raw agent-config dicts
        """Resolve the agent config through the scoped definitions port.

        Args:
            agent_id: The addressed agent.

        Returns:
            The stored agent configuration.

        Raises:
            ChatNotFoundError: When no row resolved.
        """
        if self._definitions is None:
            logger.warning("chat agent check skipped: definitions unwired")
            stored = None
        else:
            stored = await self._definitions.get_agent(agent_id)
        return ensure_agent_found(stored, agent_id)

    def _ensure_chat_channel(
        self,
        config: dict[str, Any],  # why: the engine seam is raw agent-config dicts
        agent_id: str,
    ) -> None:
        """Reject posts to agents that serve no chat channel.

        Args:
            config: The resolved agent configuration.
            agent_id: The addressed agent (for the error details).

        Raises:
            ChatChannelError: When `chat` is not among the agent's channels.
        """
        channels = config.get(C.AGENT_CHANNELS_KEY, list(C.DEFAULT_CHANNELS))
        if not isinstance(channels, list) or C.CHAT_CHANNEL not in channels:
            raise ChatChannelError(
                C.CHANNEL_MISMATCH_MESSAGE,
                details={"agent_id": agent_id},
            )

    async def _load_or_create_session(
        self, session_id: str | None, agent_id: str, tenant_id: str, user_id: str | None
    ) -> ChatSession:
        """Resume a tenant-owned session for this agent, or mint a fresh one.

        Args:
            session_id: Resume key, or `None` to start a session.
            agent_id: The addressed agent (must own a resumed session).
            tenant_id: Request tenant, stamped on minted rows.
            user_id: Acting user for the audit fields, when known.

        Returns:
            The resumed or minted session.

        Raises:
            ChatNotFoundError: A given id resolved to nothing, or to a
                session owned by another agent.
        """
        if session_id is None:
            # `new_secure_id`, not `new_id`: the public widget route hands this
            # id to an anonymous caller as the sole proof of owning this
            # session (no cookie, no per-visitor credential) — it must resist
            # guessing, not just collisions (session hardening pass).
            return ChatSession(
                session_id=new_secure_id(C.SESSION_ID_PREFIX),
                agent_id=agent_id,
                tenant_id=tenant_id,
                created_by=user_id,
                updated_by=user_id,
            )
        session = ensure_session_found(await self._repository.get_session(session_id), session_id)
        if session.agent_id != agent_id:
            raise ChatNotFoundError(
                C.SESSION_UNKNOWN_MESSAGE,
                details={"session_id": session_id},
            )
        return session
