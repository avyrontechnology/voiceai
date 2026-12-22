# Spec 0096: translate a console session's partner into the engine tenant

## Problem
Since login moved to console-core, the engine receives a console JWT whose `partner_id` is a partner UUID. Engine data
is keyed by tenant ObjectId hex (the `tenants` row whose slug is the partner UUID). The console path set
`Principal.tenant_id = partner UUID`, so every tenant check compared an ObjectId with a UUID: an existing owner got
`404 User not found` on `/auth/me`, and a freshly onboarded workspace (no tenant row yet) would hit the same wall on
every tenant-scoped route. Only the legacy login mapped partner -> tenant (`AuthService.tenant_for_partner`).

## Behaviour
- `CONSOLE_TENANT_BRIDGE` (default **false**: deploying changes nothing). When true, `ConsolePrincipalResolver` sets a
  console **session** principal's `tenant_id` to `tenant_for_partner(partner_id)` (existing tenant, or one created on
  first use). The raw UUID is kept on the new `Principal.partner_id` (also in the cached principal payload).
- API-key principals are **not** changed here (Talko service keys and `key_mirror` use their own tenant handling).
- `me()` for a user with no local record compares the console-reported partner with `principal.partner_id` (falling
  back to `tenant_id` when it is absent) and stamps the mapped `tenant_id` on the returned user.
- A console-core outage during that lookup raises `DependencyUnavailableError` (503) instead of 401, so a transient
  failure no longer signs the user out. An unknown user is still 401.

## Out of scope
No data migration or tenant reassignment, no password/session changes, no UI changes.

## Tests
`test_console_tenant_bridge.py`: bridge off keeps the raw id; on maps to the existing tenant and keeps `partner_id`;
first use creates exactly one tenant and is stable; two partners never share a tenant; the cached principal keeps the
mapped tenant and partner; `me()` passes for a legacy user once translated and still rejects another partner's tenant;
console-only user gets the mapped tenant, a partner mismatch and an unknown user are 401, an outage is 503.
