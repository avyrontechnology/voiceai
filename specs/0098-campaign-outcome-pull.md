# 0098 — Campaign outcome pull (phase 1 of the outcome loop)

## Why
Talko pushes `call.completed` only for answered/missed calls and the engine's reconciler had no source to ask, so a missed webhook left an attempt `accepted` until the 6 h give-up.

## Behaviour
- Talko: read-only RPC `GetCallByRef(partner_id, external_ref)` returns the stored CDR result. `finished` is true only for final states (`answered`, `missed`); the lookup is partner-scoped.
- Engine: `TalkoOutcomeSource` (an `OutcomeSource`) asks Talko for a stale `accepted` attempt and returns an `OutcomeReport` only for a finished call. Unknown, unfinished, or any Talko error returns `None`: the reconciler asks again next round and never guesses. The worker wires it whenever the dial provider is `talko`.
- Results go through the unchanged `OutcomeProcessor.apply`, so the pull and the webhook converge on one state and one charge.

## Not in scope (later phases)
Webhook registration and secret, busy/failed status mapping, final recipient state after give-up, recording/transcript linking and UI.

## Tests
Source: finished answered/missed, zero-talk answered, not found, unfinished, Talko error/timeout, missing partner; reconciler end to end with a single charge. Talko: final vs in-progress statuses, partner scoping, input validation.

## Rollout
Deploy Talko first (new RPC is additive), then the engine and worker.
