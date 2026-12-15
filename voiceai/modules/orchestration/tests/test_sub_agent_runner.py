"""SubAgentRunner units: fakes for every collaborator Protocol, no container, no network.

Mirrors `chat/tests/test_service.py`'s fake-double style — each Protocol
collaborator is a small hand-written double, never a mock framework.
"""

from __future__ import annotations

from typing import Any

from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute
from voiceai.modules.orchestration.repository import OrchestrationRepository
from voiceai.modules.orchestration.service import OrchestrationService
from voiceai.modules.orchestration.sub_agent_runner import SubAgentRunner

PARENT_ID = "agent-parent"
CHILD_ID = "agent-child"
SESSION_ID = "ses_1"
TENANT_ID = "tenant-1"


class _FakeDefinitions:
    def __init__(self, configs: dict[str, dict[str, Any]]) -> None:
        self.configs = configs

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        return self.configs.get(agent_id)


class _FakeStream:
    """Answers one canned turn per call, in order (list of dicts: tokens + optional tool_calls)."""

    def __init__(self, turns: list[dict[str, Any]]) -> None:
        self.turns = list(turns)
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self, messages, tools=None, model=None):
        self.calls.append(messages)
        return self._stream(self.turns.pop(0))

    async def _stream(self, turn: dict[str, Any]):
        if turn.get("text"):
            yield {"type": "token", "text": turn["text"]}
        if turn.get("tool_calls"):
            yield {"type": "tool_calls", "calls": turn["tool_calls"]}


class _FakeToolsCatalog:
    async def schemas_for_refs(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": ref}} for ref in tool_refs]


class _Result:
    def __init__(self, *, success: bool, data: Any = None, result_summary: str = "") -> None:
        self.success = success
        self.data = data
        self.result_summary = result_summary


class _FakeToolExecutor:
    def __init__(self, result: _Result | None = None) -> None:
        self.result = result or _Result(success=True, data={"ok": True})
        self.calls: list[str] = []

    async def execute_tool(self, *, tool_id, arguments, agent_snapshot, tenant, session_id=None):
        self.calls.append(tool_id)
        return self.result


async def _orchestration_with_route(active: bool = True) -> OrchestrationService:
    db = InMemoryDatabase()
    repository = OrchestrationRepository(
        InMemoryRepository(db, Collections.AGENT_ROUTES, AgentRoute),
        InMemoryRepository(db, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog),
    )
    service = OrchestrationService(repository)
    route = await service.create_route(PARENT_ID, CHILD_ID, None)
    if not active:
        route.is_active = False
        await repository.save_route(route)
    return service


def _runner(
    *,
    orchestration: OrchestrationService,
    definitions: _FakeDefinitions | None = None,
    stream: _FakeStream | None = None,
    tool_executor: _FakeToolExecutor | None = None,
) -> SubAgentRunner:
    return SubAgentRunner(
        definitions=definitions,
        stream=stream,
        tools_catalog=_FakeToolsCatalog(),
        tool_executor=tool_executor or _FakeToolExecutor(),
        orchestration=orchestration,
        tenant_id=TENANT_ID,
    )


async def test_run_refuses_a_target_that_is_not_an_active_route() -> None:
    orchestration = await _orchestration_with_route(active=False)
    runner = _runner(orchestration=orchestration, definitions=_FakeDefinitions({CHILD_ID: {}}))

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="do it", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_FAILED
    assert result.findings == ""


async def test_run_refuses_when_definitions_are_unwired() -> None:
    orchestration = await _orchestration_with_route()
    runner = _runner(orchestration=orchestration, definitions=None)

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="do it", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_FAILED


async def test_run_refuses_an_unresolvable_sub_agent_config() -> None:
    orchestration = await _orchestration_with_route()
    runner = _runner(orchestration=orchestration, definitions=_FakeDefinitions({}))

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="do it", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_FAILED


async def test_run_answers_directly_when_the_model_calls_no_tools() -> None:
    orchestration = await _orchestration_with_route()
    stream = _FakeStream(turns=[{"text": "the answer"}])
    runner = _runner(orchestration=orchestration, definitions=_FakeDefinitions({CHILD_ID: {}}), stream=stream)

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="do it", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_SUCCESS
    assert result.findings == "the answer"


async def test_run_executes_a_requested_tool_then_answers() -> None:
    orchestration = await _orchestration_with_route()
    stream = _FakeStream(
        turns=[
            {"tool_calls": [{"id": "call_1", "name": "lookup", "arguments": {}}]},
            {"text": "done"},
        ]
    )
    tool_executor = _FakeToolExecutor(_Result(success=True, data={"found": True}))
    runner = _runner(
        orchestration=orchestration,
        definitions=_FakeDefinitions({CHILD_ID: {"tool_refs": ["lookup"]}}),
        stream=stream,
        tool_executor=tool_executor,
    )

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="look it up", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_SUCCESS
    assert result.findings == "done"
    assert tool_executor.calls == ["lookup"]


async def test_run_refuses_nested_delegation_without_calling_the_executor() -> None:
    """Hard two-tier limit: the sub-agent's own tool list never includes the delegate tool,
    and even if the model calls it anyway, the executor never sees that call."""
    orchestration = await _orchestration_with_route()
    stream = _FakeStream(
        turns=[
            {"tool_calls": [{"id": "call_1", "name": C.DELEGATE_TOOL_NAME, "arguments": {}}]},
            {"text": "gave up"},
        ]
    )
    tool_executor = _FakeToolExecutor()
    runner = _runner(
        orchestration=orchestration,
        definitions=_FakeDefinitions({CHILD_ID: {"tool_refs": [C.DELEGATE_TOOL_ID]}}),
        stream=stream,
        tool_executor=tool_executor,
    )

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="try to delegate", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_SUCCESS
    assert tool_executor.calls == []


async def test_run_exhausts_the_tool_loop_budget_as_incomplete() -> None:
    orchestration = await _orchestration_with_route()
    turns = [{"tool_calls": [{"id": f"call_{i}", "name": "lookup", "arguments": {}}]} for i in range(C.MAX_TOOL_LOOP_ITERATIONS)]
    stream = _FakeStream(turns=turns)
    runner = _runner(
        orchestration=orchestration,
        definitions=_FakeDefinitions({CHILD_ID: {"tool_refs": ["lookup"]}}),
        stream=stream,
    )

    result = await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="loop forever", session_id=SESSION_ID
    )

    assert result.status == C.STATUS_INCOMPLETE


async def test_run_records_an_invocation_log_row() -> None:
    db = InMemoryDatabase()
    logs = InMemoryRepository(db, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog)
    repository = OrchestrationRepository(InMemoryRepository(db, Collections.AGENT_ROUTES, AgentRoute), logs)
    orchestration = OrchestrationService(repository)
    await orchestration.create_route(PARENT_ID, CHILD_ID, None)
    stream = _FakeStream(turns=[{"text": "the answer"}])
    runner = _runner(orchestration=orchestration, definitions=_FakeDefinitions({CHILD_ID: {}}), stream=stream)

    await runner.run(
        parent_agent_id=PARENT_ID, target_agent_id=CHILD_ID, task_instruction="do it", session_id=SESSION_ID
    )

    from voiceai.common.pagination import PaginationParams

    page = await logs.list(PaginationParams(page=1, page_size=10))
    assert len(page.items) == 1
    assert page.items[0].parent_agent_id == PARENT_ID
    assert page.items[0].sub_agent_id == CHILD_ID
    assert page.items[0].status == C.STATUS_SUCCESS
