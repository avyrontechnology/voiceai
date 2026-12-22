# 0103 — Find calls by campaign attempt id without reading every execution

## Why
`GET /executions?external_ref=` (spec 0101) read every execution of the tenant and filtered in memory. Opening a recipient's call history made that read once per connected attempt. Production holds 212 executions, 210 of them in the pre-0080 `{payload: ...}` shape, which typed database queries cannot see, so list and stats must keep reading everything. Only the reference lookup changes.

## Behaviour
- `external_ref` is a repeatable query parameter (at most 50 values; more is a 422). Each value is looked up with an equality query that the database runs, stamped with the tenant, active rows only, over a new index `(tenant_id, external_ref)` (not unique).
- A call placed for a campaign attempt is always saved in the typed shape (`external_ref` did not exist before it), so the typed read cannot miss one.
- Other filters (`agent_id`, `batch_id`, `status`) still apply to the result. No `external_ref` parameter: the list behaves exactly as before, including legacy rows. Stats and latency are untouched.
- The index is created once per process before the first reference lookup; a missing server (tests, dev) skips it.

## Not in this spec
Paging and database-side filtering for list and stats; that needs the 210 legacy rows rewritten (additive) first.

## Tests
Mixed legacy and flat rows (list, stats and filters unchanged), one and several references, repeats, empty list, other tenant with the same id, soft-deleted row, combined filters, index ensured only for reference lookups, index shape, HTTP repeat and cap.
