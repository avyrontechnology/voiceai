# chat RUNBOOK

Owner: `squad-platform` (#squad-platform).

## Alerts

- 404 spike on POST: agent resolution failing (definitions store or tenant).
- 400 spike: non-chat agents addressed (builder misconfiguration).
- `error` SSE frames: mid-stream failures (LLM runner down, tool-call budget
  exhausted) never surface as HTTP 5xx once the stream has started — check
  the chat logger's `error_id` for the stack, not the HTTP status code.

## Scaling

Stateless service; history bounded at 100 messages per session.

## Rollback

Revert the owning spec's merge; no migrations in normal operation.
