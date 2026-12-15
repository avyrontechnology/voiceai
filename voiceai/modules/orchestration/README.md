# orchestration README

Multi-agent delegation (Feature 5, Obotaai/Makunai feature-parity effort): an
agent's turn can delegate a sub-task to another agent and get its findings
back, bounded to one level deep. Mongo-native by design, same decision as
`lead_lists` — no Postgres anywhere in this codebase.

v1 scope is chat-path only: `ChatService` injects the `delegate_to_agent`
tool schema and a prompt addendum when the agent has active routes and the
global flag is on; the voice pipeline's own prompt/tool-schema assembly
(`task_manager.py`/`composition.py`/`LLMEngine`) is a deliberately separate,
not-yet-started follow-up, flagged because it is the highest-risk, most
shared code path in the system. `ToolExecutor`/`core/container.py` changes
this module requires are shared with voice today regardless (voice already
runs every live call through `ToolExecutor`), so the voice test suite is
run against them even though no voice-side prompt wiring exists yet.

Delegation is sequential and single-level only in v1: no `parallel`
execution mode, and a sub-agent's own tool list always excludes
`delegate_to_agent` — a sub-agent cannot delegate further
(`NESTED_DELEGATION_MESSAGE`, a fixed refusal, not a second run).

`AgentRoute`/`AgentInvocationLog` are new collections; `Execution` (the
billing/transcript record) is never touched by this module.
