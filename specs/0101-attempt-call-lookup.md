# 0101 — Find a campaign attempt's call (phase D)

## Why
Each phone call from a campaign saves one execution with the attempt id as `external_ref` (spec 0099). The UI could not reach it from the attempt.

## Behaviour
`GET /executions?external_ref=<attempt id>` returns only the call placed for that attempt. The lookup reads through the tenant-scoped executions store, so it never returns another tenant's call. No new stored link and no coupling from campaigns to executions.

## Tests
Filter by `external_ref`; unknown id returns nothing; a second tenant sees nothing.
