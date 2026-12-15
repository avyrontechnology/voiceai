# orchestration CONTRACT

Owner: `squad-platform`.

## Routes

- `POST /api/v1/agents/{agent_id}/routes` — declare a new delegation route
  from `agent_id` to `child_agent_id` (body: `child_agent_id`, optional
  `routing_description`).
- `GET /api/v1/agents/{agent_id}/routes` — list routes declared for `agent_id`.
- `DELETE /api/v1/agents/{agent_id}/routes/{route_id}` — soft-delete one route.

## Cross-module surface

- `OrchestrationService.active_routes_for(parent_agent_id)` is read by
  `chat/service.py`'s `ChatOrchestrationPort` wiring once per turn, to decide
  whether to append the synthetic `delegate_to_agent` tool and prompt
  addendum. Never the reverse import — `orchestration` never imports `chat`
  at module scope; `sub_agent_runner.py` only defines local Protocols that
  the container's concrete `chat` objects structurally satisfy.
- `tools/executor.py`'s `ToolExecutor` dispatches the fixed canonical id
  `orchestration:delegate_to_agent` (`constants.DELEGATE_TOOL_ID`) to a
  `SubAgentRunnerPort`-typed collaborator set via `set_sub_agent_runner(...)`
  — a late-bound setter, not a constructor cycle (see `core/container.py`'s
  `_build_tool_executor`).

## Gating

Two independent gates, both required: `Environment.orchestration_enabled`
(global kill switch) AND the parent agent having at least one *active*
`AgentRoute` row (the per-agent opt-in). Routes existing is itself the
opt-in — there is no separate "enable orchestration for this agent" flag.

## Hard two-tier limit

A sub-agent run strips `delegate_to_agent` from its own tool list and
refuses it outright if the model still calls it (`NESTED_DELEGATION_MESSAGE`)
— nested delegation never reaches a second `SubAgentRunner.run`.

## Events

- in: none (HTTP CRUD + in-process delegation calls only).
- out: none (synchronous; `AgentInvocationLog` rows are an audit trail, not
  an event stream).
