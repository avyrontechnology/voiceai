"""Feature 5 (multi-agent orchestration) container wiring, split out of `container.py`.

Hoisted into its own file the moment it landed (not left to grow past the
hard 1,500-line ceiling first, spec 0019 M0) — `container.py` already names
its own follow-on split in `tests/arch/test_size_budgets.py::SIZE_DEBT`
(spec-0058), so a second grower gets its own file from day one instead of
compounding that debt.
"""

from __future__ import annotations

from typing import Any

__all__ = ["build_orchestration_repository", "build_orchestration_service", "wire_sub_agent_runner"]


def build_orchestration_repository(db_client: Any, tenant_id: str) -> Any:
    """Build the `agent_routes`/`agent_invocation_logs` tenant views (Feature 5).

    Hoisted so both `wire_sub_agent_runner` (called from `container.py`'s
    `_build_tool_executor`) and `build_orchestration_service` (the
    HTTP-facing route CRUD) build identical views off one ambient tenant
    read.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.orchestration.models import AgentInvocationLog, AgentRoute
    from voiceai.modules.orchestration.repository import OrchestrationRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    routes_view: Any = TenantScopedRepository(
        factory(db_client, Collections.AGENT_ROUTES, AgentRoute), tenant_id, Collections.AGENT_ROUTES
    )
    logs_view: Any = TenantScopedRepository(
        factory(db_client, Collections.AGENT_INVOCATION_LOGS, AgentInvocationLog),
        tenant_id,
        Collections.AGENT_INVOCATION_LOGS,
    )
    return OrchestrationRepository(routes_view, logs_view)


def build_orchestration_service(db_client: Any, agent_definitions: Any) -> Any:
    """Build the orchestration route-management service (Feature 5, HTTP-facing)."""
    from voiceai.common.tenancy import current_tenant
    from voiceai.modules.orchestration.service import OrchestrationService

    tenant_id = current_tenant().tenant_id
    return OrchestrationService(build_orchestration_repository(db_client, tenant_id), agent_definitions)


def wire_sub_agent_runner(
    executor: Any, tenant_id: str, agent_definitions: Any, tools_service: Any, orchestration_service: Any
) -> None:
    """Build this request's `SubAgentRunner` and bind it onto `executor` (Feature 5).

    `SubAgentRunner` needs the already-built `executor` to run a delegated
    sub-agent's own tool calls, so `container.py`'s `_build_tool_executor`
    calls this only after constructing it — a late-bound setter
    (`executor.set_sub_agent_runner`), not a constructor cycle (see that
    method's docstring).
    """
    from voiceai.modules.chat.adapters.llm import stream_chat_turn
    from voiceai.modules.chat.adapters.tools import ChatToolsCatalog
    from voiceai.modules.orchestration.sub_agent_runner import SubAgentRunner

    sub_agent_runner = SubAgentRunner(
        definitions=agent_definitions,
        stream=stream_chat_turn,
        tools_catalog=ChatToolsCatalog(tools_service),
        tool_executor=executor,
        orchestration=orchestration_service,
        tenant_id=tenant_id,
    )
    executor.set_sub_agent_runner(sub_agent_runner)
