# orchestration RUNBOOK

Owner: `squad-platform` (#squad-platform).

## Alerts

- 400 spike on `POST /agents/{agent_id}/routes`: self-reference
  (`parent_agent_id == child_agent_id`) or an unknown child agent — usually
  a UI/builder mismatch, not a service fault.
- 404 spike: unknown/foreign `route_id`, or a `route_id` that does not
  belong to the addressed `agent_id` (confused-deputy guard).
- 409 spike: duplicate route creation for the same (parent, child) pair —
  the UI should already be hiding agents with an existing route.
- Repeated `"could not record invocation log"` warnings: the audit write is
  advisory and never fails the parent turn, but a sustained run of these
  means the `agent_invocation_logs` collection itself is unhealthy — check
  Mongo write capacity, not this module's logic.
- Repeated `"delegation refused: ..."` warnings at volume on one tenant:
  either a stale route (child agent deleted, route not cleaned up) or a
  prompt-injection attempt to call `delegate_to_agent` with an id the
  parent was never routed to — both are refused safely either way.

## Scaling

Stateless service; one delegation call runs a bounded sub-agent loop
(`MAX_TOOL_LOOP_ITERATIONS`, `SUB_AGENT_TIMEOUT_SECONDS`) inline within the
parent turn's own request — no background workers, no task queue (none
exists anywhere in this codebase).

## Rollback

Flip `ORCHESTRATION_ENABLED=false` (global kill switch — takes effect on
next request, no restart-order dependency) or delete the offending agent's
routes; no migrations in normal operation (`agent_routes` and
`agent_invocation_logs` are new collections with no prior schema).
