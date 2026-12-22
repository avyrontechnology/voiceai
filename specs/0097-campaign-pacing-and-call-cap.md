# 0097 — Campaign pacing ratio and per-campaign max call duration

## Why
Operators need to (a) dial ahead of the agent's concurrency to absorb unanswered calls and (b) cap call length per campaign, not only per agent.

## Behaviour
- `pacing_ratio` (int 1–5, default 1): in-flight allowance = `max_concurrency × pacing_ratio`. Partner cap and per-line capacity still apply. Ratio 1 is identical to previous behaviour.
- `max_call_seconds` (int 10–3600, optional): sent to Talko in `PlaceCall.max_call_seconds`; Talko puts it in call `context_data.max_call_duration_seconds` (also used for the Piopiy hard cap). The voice session's hangup watchdog prefers it over the agent's `call_terminate`. Absent → agent default.
- Existing campaigns and clients are unchanged (both fields optional with safe defaults). Retry campaigns copy both fields.

## Not in scope
Adaptive pacing from answer rate (needs Talko outcome reporting), scheduled launch, daily budget.

## Tests
Capacity (ratio multiplies, partner cap holds, default 1), dial adapter forwards cap, hangup helper precedence and bad values, Talko servicer forwards the field.

## Rollout
Deploy Talko first (new optional proto field is backward compatible), then the engine, then the UI.
