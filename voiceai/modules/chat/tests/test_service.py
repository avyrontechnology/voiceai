"""ChatService units over hand-built fakes: no container, no network (spec 0038, Phase D).

The definitions, streaming, tools-catalog and tool-executor seams are
hand-built fakes; the repository is the real `ChatSessionsRepository` over an
in-memory database (agents-test precedent), so the natural-key pin and the
per-agent scan run for real. Every pin below targets the spec contract, not
the wiring:

* unknown/foreign agent ids resolve through the scoped definitions as missing
  (404, one code for both — no validity oracle);
* agents without the ``chat`` channel reject the turn (400 channel mismatch);
* a session id only works against its own agent (confused-deputy guard, 404);
* history stays bounded at 100 messages on write (oldest drop);
* a blank turn never reaches the LLM and never writes a session (400);
* a tool call the model requests runs through the injected executor, its
  result rides back to the model as a `tool`-role turn, and the loop repeats
  until the model answers with plain text.

`post_message(session_id, agent_id, tenant_id, user_id, email, content)`
returns `(session_id, event_stream)` — the session id is known before any
streaming starts (pre-stream validation), and the stream must be drained to
persist the turn (the `_drain` helper below does this for every pin).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules.chat import constants as C
from voiceai.modules.chat.errors import ChatChannelError, ChatInvalidError, ChatNotFoundError
from voiceai.modules.chat.models import ChatMessage, ChatSession
from voiceai.modules.chat.repository import ChatSessionsRepository
from voiceai.modules.chat.service import ChatService

AGENT_ID = "3fff90ea-cc96-4ac0-a888-ef0718bf8628"
OTHER_AGENT_ID = "9c8b7a6f-5e4d-3c2b-1a09-876543210fed"
UNKNOWN_AGENT_ID = "00000000-0000-0000-0000-000000000000"
REPLY_TEXT = "Hello from the fake brain."
TENANT_ID = "acme"
USER_ID = "u-1"
USER_EMAIL = "u@example.com"
TOOL_ID = "http:get_weather"
#: Spec 0038 pins the per-session history bound at 100 messages (oldest drop).
HISTORY_CAP = 100


def _chat_config(tool_refs: list[str] | None = None) -> dict[str, Any]:
    """An agent config dict serving the chat channel, optionally with tool refs."""
    config: dict[str, Any] = {"agent_name": "Chat", "channels": ["chat"], "tasks": []}
    if tool_refs:
        config["tool_refs"] = tool_refs
    return config


def _voice_config() -> dict[str, Any]:
    """An agent config dict serving voice only (no chat channel)."""
    return {"agent_name": "Voice", "channels": ["voice"], "tasks": []}


class FakeDefinitions:
    """In-memory definitions double; missing ids read as missing (scoped-port semantics)."""

    def __init__(self, records: dict[str, dict[str, Any]] | None = None) -> None:
        self.records: dict[str, dict[str, Any]] = dict(records or {})

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        """Answer the stored config, or `None` for unknown-or-foreign ids."""
        return self.records.get(agent_id)


class FakeSessions(ChatSessionsRepository):
    """The real sessions repository over an in-memory database (agents-test precedent).

    No tenant filter above the driver — each test is single-tenant, and the
    natural-key pin plus the per-agent scan run for real instead of faked.
    """

    def __init__(self) -> None:
        super().__init__(InMemoryRepository(InMemoryDatabase(), Collections.CHAT_SESSIONS, ChatSession))


class FakeStream:
    """`ChatStreamPort` double: streams one canned turn per call, then exhausts.

    Each entry in `turns` is either a plain string (one token, no tool calls)
    or `{"tool_calls": [{"id", "name", "arguments"}]}` to request tool calls
    for that round. Records every call's messages and tools for inspection.
    """

    def __init__(self, turns: list[Any] | None = None) -> None:
        self.turns: list[Any] = turns if turns is not None else [REPLY_TEXT]
        self.calls: list[list[dict[str, Any]]] = []
        self.tools_seen: list[list[dict[str, Any]] | None] = []
        self._index = 0

    async def __call__(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Record the call, then stream the next scripted turn."""
        self.calls.append(list(messages))
        self.tools_seen.append(tools)
        turn = self.turns[min(self._index, len(self.turns) - 1)]
        self._index += 1
        if isinstance(turn, dict):
            yield {"type": "tool_calls", "calls": turn["tool_calls"]}
        else:
            yield {"type": "token", "text": turn}


class FakeToolsCatalog:
    """`ChatToolsCatalogPort` double: one fixed schema per known ref."""

    async def schemas_for_refs(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        """Answer one trivial function schema per ref."""
        return [{"type": "function", "function": {"name": ref, "parameters": {}}} for ref in tool_refs]


class _Result:
    """Stand-in `ToolExecutionResult` — only the fields the service reads."""

    def __init__(self, *, success: bool, data: Any = None, result_summary: str = "") -> None:
        self.success = success
        self.data = data
        self.result_summary = result_summary


class FakeToolExecutor:
    """`ChatToolExecutorPort` double: answers a canned result per call, recording each."""

    def __init__(self, result: _Result | None = None) -> None:
        self.result = result if result is not None else _Result(success=True, data={"temp_f": 72}, result_summary="ok")
        self.calls: list[dict[str, Any]] = []

    async def execute_tool(
        self,
        *,
        tool_id: str,
        arguments: dict[str, Any],
        agent_snapshot: Any,
        tenant: str,
        session_id: str | None = None,
    ) -> Any:
        """Record the call and answer the canned result."""
        self.calls.append({"tool_id": tool_id, "arguments": arguments, "tenant": tenant, "agent_id": agent_snapshot.agent_id})
        return self.result


def _service(
    definitions: FakeDefinitions,
    sessions: FakeSessions | None = None,
    stream: FakeStream | None = None,
    tools_catalog: FakeToolsCatalog | None = None,
    tool_executor: FakeToolExecutor | None = None,
    orchestration: Any | None = None,
    orchestration_enabled: bool = False,
) -> tuple[ChatService, FakeSessions, FakeStream]:
    """Assemble a service around fakes, returning the doubles for inspection."""
    store = sessions if sessions is not None else FakeSessions()
    llm = stream if stream is not None else FakeStream()
    service = ChatService(
        repository=store,
        definitions=definitions,
        stream=llm,
        tools_catalog=tools_catalog,
        tool_executor=tool_executor,
        orchestration=orchestration,
        orchestration_enabled=orchestration_enabled,
    )
    return service, store, llm


async def _drain(events: AsyncIterator[dict[str, Any]]) -> dict[str, Any]:
    """Consume a reply stream into `{"reply": str, "events": [...]}` for easy assertions."""
    collected = [event async for event in events]
    reply = "".join(event["text"] for event in collected if event["type"] == C.SSE_EVENT_TOKEN)
    return {"reply": reply, "events": collected}


async def _turn(
    service: ChatService,
    content: str = "hi",
    session_id: str | None = None,
    agent_id: str = AGENT_ID,
) -> dict[str, Any]:
    """Post one turn as the acme owner and drain its reply stream."""
    session_id, events = await service.post_message(
        session_id=session_id,
        agent_id=agent_id,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        email=USER_EMAIL,
        content=content,
    )
    result = await _drain(events)
    result["session_id"] = session_id
    return result


def _messages(count: int) -> list[ChatMessage]:
    """Alternating user/assistant messages with distinct content (`m0` …)."""
    return [ChatMessage(role="user" if i % 2 == 0 else "assistant", content=f"m{i}") for i in range(count)]


def _session(agent_id: str = AGENT_ID, count: int = 0, session_id: str = "ses-seed") -> ChatSession:
    """A stored session for one agent with `count` seeded messages."""
    return ChatSession(session_id=session_id, agent_id=agent_id, messages=_messages(count))


async def test_first_post_creates_a_session_and_returns_the_reply() -> None:
    """A `None` session id mints a session, persists both turns, and returns the LLM text."""
    service, store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    result = await _turn(service, content="hello")

    assert result["session_id"]
    assert result["reply"] == REPLY_TEXT
    assert result["events"][-1]["type"] == C.SSE_EVENT_DONE
    saved = await store.get_session(result["session_id"])
    assert saved is not None
    assert saved.agent_id == AGENT_ID
    assert [message.role for message in saved.messages] == ["user", "assistant"]
    assert saved.messages[0].content == "hello"
    assert saved.messages[1].content == REPLY_TEXT


async def test_minted_session_ids_carry_bearer_credential_strength_entropy() -> None:
    """Session hardening pin: a fresh session id is `new_secure_id` (128-bit), not
    `new_id` (48-bit) — the public widget route hands this id to an anonymous
    caller as the sole proof of owning the session, so it must resist guessing."""
    service, _store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    result = await _turn(service, content="hello")

    prefix, _, suffix = result["session_id"].partition("_")
    assert prefix == "ses"
    assert len(suffix) == 32
    int(suffix, 16)  # non-hex suffix would raise


async def test_second_post_continues_the_same_session() -> None:
    """A known session id appends a second turn instead of minting a session."""
    service, store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    first = await _turn(service, content="one")
    second = await _turn(service, content="two", session_id=first["session_id"])

    assert second["session_id"] == first["session_id"]
    assert second["reply"] == REPLY_TEXT
    saved = await store.get_session(first["session_id"])
    assert saved is not None
    assert len(saved.messages) == 4


async def test_llm_sees_system_prompt_then_full_history_inline() -> None:
    """Each turn passes system-first full history (no sessionful LLM client)."""
    service, _store, llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    first = await _turn(service, content="one")
    await _turn(service, content="two", session_id=first["session_id"])

    turn = llm.calls[-1]
    assert turn[0]["role"] == "system"
    assert turn[-1] == {"role": "user", "content": "two"}
    assert len(turn) == 4


async def test_unknown_agent_is_a_404() -> None:
    """An agent id with no definition reads as missing (404, no validity oracle)."""
    service, _store, _llm = _service(FakeDefinitions({}))

    with pytest.raises(ChatNotFoundError):
        await _turn(service, agent_id=UNKNOWN_AGENT_ID)


async def test_foreign_agent_matches_unknown_exactly() -> None:
    """A foreign-tenant id resolves through the scoped port as `None`: same 404, same code."""
    service, _store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    with pytest.raises(ChatNotFoundError) as exc_info:
        await _turn(service, agent_id=OTHER_AGENT_ID)

    assert exc_info.value.http_status == 404


async def test_voice_only_agent_is_a_channel_mismatch() -> None:
    """An agent without the chat channel rejects the turn loudly (400, never 404)."""
    service, _store, _llm = _service(FakeDefinitions({AGENT_ID: _voice_config()}))

    with pytest.raises(ChatChannelError) as exc_info:
        await _turn(service)

    assert exc_info.value.http_status == 400


async def test_session_owned_by_another_agent_is_a_404() -> None:
    """The confused-deputy guard: a session id only works against its own agent."""
    store = FakeSessions()
    await store.save_session(_session(OTHER_AGENT_ID, session_id="ses-other"))
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config(), OTHER_AGENT_ID: _chat_config()}), store
    )

    with pytest.raises(ChatNotFoundError):
        await _turn(service, session_id="ses-other")


async def test_history_cap_drops_the_oldest_messages() -> None:
    """The 101st turn evicts the oldest: the store never holds more than 100 messages."""
    store = FakeSessions()
    await store.save_session(_session(AGENT_ID, HISTORY_CAP, session_id="ses-full"))
    service, _store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}), store)

    result = await _turn(service, content="new", session_id="ses-full")

    saved = await store.get_session(result["session_id"])
    assert saved is not None
    assert len(saved.messages) == HISTORY_CAP
    assert all(message.content != "m0" for message in saved.messages)
    assert saved.messages[-1].content == REPLY_TEXT


async def test_blank_content_is_rejected_before_any_store_or_llm_work() -> None:
    """A whitespace-only turn never reaches the LLM and never writes a session (400)."""
    service, store, llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))

    with pytest.raises(ChatInvalidError) as exc_info:
        await _turn(service, content="   ")

    assert exc_info.value.http_status == 400
    assert await store.list_sessions(AGENT_ID) == []
    assert llm.calls == []


async def test_history_lists_sessions_for_the_agent() -> None:
    """`get_history` answers the tenant's sessions for one agent, as stored."""
    service, store, _llm = _service(FakeDefinitions({AGENT_ID: _chat_config()}))
    await _turn(service, content="hello")

    history = await service.get_history(AGENT_ID, TENANT_ID)

    assert len(history) == 1
    assert history[0].agent_id == AGENT_ID
    assert await store.list_sessions(UNKNOWN_AGENT_ID) == []


async def test_tool_call_runs_through_the_executor_and_feeds_the_result_back() -> None:
    """A model-requested tool call executes, its result rides back as a `tool` turn, loop continues."""
    llm = FakeStream(turns=[{"tool_calls": [{"id": "call_1", "name": TOOL_ID, "arguments": {"city": "nyc"}}]}, REPLY_TEXT])
    executor = FakeToolExecutor(result=_Result(success=True, data={"temp_f": 72}, result_summary="fetched"))
    service, store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config(tool_refs=[TOOL_ID])}),
        stream=llm,
        tools_catalog=FakeToolsCatalog(),
        tool_executor=executor,
    )

    result = await _turn(service, content="weather?")

    assert result["reply"] == REPLY_TEXT
    event_types = [event["type"] for event in result["events"]]
    assert C.SSE_EVENT_TOOL_CALL in event_types
    assert C.SSE_EVENT_TOOL_RESULT in event_types
    assert executor.calls == [{"tool_id": TOOL_ID, "arguments": {"city": "nyc"}, "tenant": TENANT_ID, "agent_id": AGENT_ID}]
    saved = await store.get_session(result["session_id"])
    assert saved is not None
    roles = [message.role for message in saved.messages]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assert saved.messages[1].tool_calls is not None
    assert saved.messages[1].tool_calls[0].tool_id == TOOL_ID
    assert saved.messages[2].tool_call_id == "call_1"
    # The second LLM call carries the tool's result back on the wire.
    second_call_messages = llm.calls[-1]
    assert second_call_messages[-1]["role"] == "tool"
    assert second_call_messages[-1]["tool_call_id"] == "call_1"


async def test_tool_call_refusal_surfaces_as_a_failed_result_not_a_dropped_turn() -> None:
    """When the executor refuses a call, the model sees a client-safe failure, not silence."""
    from voiceai.common.errors import AppError

    class _RefusingExecutor:
        async def execute_tool(
            self,
            *,
            tool_id: str,
            arguments: dict[str, Any],
            agent_snapshot: Any,
            tenant: str,
            session_id: str | None = None,
        ) -> Any:
            raise AppError("unknown tool")

    llm = FakeStream(turns=[{"tool_calls": [{"id": "call_1", "name": TOOL_ID, "arguments": {}}]}, REPLY_TEXT])
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config(tool_refs=[TOOL_ID])}),
        stream=llm,
        tools_catalog=FakeToolsCatalog(),
        tool_executor=_RefusingExecutor(),
    )

    result = await _turn(service, content="weather?")

    tool_result_events = [event for event in result["events"] if event["type"] == C.SSE_EVENT_TOOL_RESULT]
    assert tool_result_events[0]["success"] is False
    assert result["reply"] == REPLY_TEXT


async def test_no_tool_refs_offers_no_tools_even_when_catalog_is_wired() -> None:
    """An agent with no tool refs never gets tool schemas offered to the model."""
    llm = FakeStream(turns=[REPLY_TEXT])
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config()}),
        stream=llm,
        tools_catalog=FakeToolsCatalog(),
        tool_executor=FakeToolExecutor(),
    )

    await _turn(service, content="hi")

    assert llm.tools_seen == [None]


class _FakeRoute:
    """`AgentRoute`-shaped double: only the two fields the schema/prompt builders read."""

    def __init__(self, child_agent_id: str = "agent-child") -> None:
        self.child_agent_id = child_agent_id
        self.routing_description_override: str | None = None


class _FakeOrchestration:
    """`ChatOrchestrationPort` double answering a canned route list."""

    def __init__(self, routes: list[Any] | None = None) -> None:
        self.routes = routes if routes is not None else []
        self.calls: list[str] = []

    async def active_routes_for(self, parent_agent_id: str) -> list[Any]:
        self.calls.append(parent_agent_id)
        return self.routes


async def test_delegate_tool_is_offered_when_routes_are_active_and_the_flag_is_on() -> None:
    from voiceai.modules.orchestration import DELEGATE_TOOL_ID

    llm = FakeStream(turns=[REPLY_TEXT])
    orchestration = _FakeOrchestration([_FakeRoute()])
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config()}),
        stream=llm,
        orchestration=orchestration,
        orchestration_enabled=True,
    )

    await _turn(service, content="hi")

    assert orchestration.calls == [AGENT_ID]
    tools = llm.tools_seen[0]
    assert tools is not None
    assert any(tool["function"]["name"] == "delegate_to_agent" for tool in tools)
    assert DELEGATE_TOOL_ID  # sanity: the id orchestration appends to the allowlist is importable


async def test_delegate_tool_is_withheld_when_the_global_flag_is_off() -> None:
    llm = FakeStream(turns=[REPLY_TEXT])
    orchestration = _FakeOrchestration([_FakeRoute()])
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config()}),
        stream=llm,
        orchestration=orchestration,
        orchestration_enabled=False,
    )

    await _turn(service, content="hi")

    assert orchestration.calls == []
    assert llm.tools_seen == [None]


async def test_delegate_tool_is_withheld_when_the_agent_has_no_active_routes() -> None:
    llm = FakeStream(turns=[REPLY_TEXT])
    orchestration = _FakeOrchestration([])
    service, _store, _llm = _service(
        FakeDefinitions({AGENT_ID: _chat_config()}),
        stream=llm,
        orchestration=orchestration,
        orchestration_enabled=True,
    )

    await _turn(service, content="hi")

    assert orchestration.calls == [AGENT_ID]
    assert llm.tools_seen == [None]
