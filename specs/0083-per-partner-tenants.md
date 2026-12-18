# Spec 0083: per-partner-tenants

## Goal

Users who log in through console-core (`TALKO_CENTRAL_LOGIN`) were created
locally with `partner_id` but **no `tenant_id`**, so `_resolve_tenancy` fell back
to `DEFAULT_TENANT_ID` for all of them. Every partner therefore shared one
tenant and saw each other's agents, calls, campaigns, knowledge bases and
leads. This maps each console partner to its own Obotaai tenant: on central
login the user is stamped with the tenant of their `partner_id`, creating that
tenant on first use. Isolation then rides the existing tenancy layer
(spec 0020/0040); no module code changes.

## Non-goals

- Not changing the tenancy layer, repositories or any module's scoping.
- Not auto-migrating existing `default`-tenant data: which partner owns it is a
  business decision. A dry-run-by-default operator tool is provided; nothing
  runs it automatically.
- Not changing the local (non-central) login path or console-core.
- Not revoking already-issued tokens: a user moves tenants at their next login
  (refresh mints from the stored user row, so it follows once the row is stamped).

## Interface contracts

- `voiceai/modules/auth/service_identity.py`: `AuthIdentityMixin.tenant_for_partner(partner_id, name=None) -> str`
  returns the tenant hex whose `slug == partner_id.strip().lower()`, creating
  `Tenant(slug=partner_id, name=name or "Partner <id8>")` when absent. Guarded
  by a per-service lock with a re-read so concurrent first logins create one.
- `voiceai/modules/auth/service.py`: central `login` resolves the tenant for
  an enabled user and stamps `User.tenant_id` on create and on every login
  where it differs. A profile with no `partner_id` is **denied**
  (`ForbiddenError("This account is not linked to a partner")`) — never
  placed in the shared default tenant.
- `voiceai/modules/auth/service_base.py` / `service_admin.py`: user and invite
  administration (list users, list/delete invites, set role, delete user,
  last-owner guard) was filtered by `org_id`, which is `"default"` for every
  user, so an owner of one partner could list, re-role and delete users of
  every other partner. It now compares the stamped tenant (`_in_scope`): if
  either side has a concrete tenant the tenants must match; only two
  unstamped legacy rows fall back to the org comparison.
- `voiceai/tooling/reassign_default_tenant.py`: operator CLI
  `--partner-id <uuid> [--apply]`; dry-run (counts only) unless `--apply`.

## Data model

New `tenants` rows (existing collection/model), one per partner, slug = partner
uuid. `User.tenant_id` for console users becomes the partner tenant hex. No
schema change. Legacy rows keep their old `tenant_id` until the tool moves them.

## Security notes

Fail closed: no `partner_id` → no login. Tenant slug derives only from the
console-core-asserted `partner_id`, never from client input. Identifiers only
in logs (partner id, tenant hex); no payloads. Moving data between tenants is
an explicit, audited operator action, dry-run by default.

## Architecture delta

None: logic lives in the existing `auth` module (`service.py`, `service_identity.py`); the
operator tool lives in `voiceai/tooling/`. No new cross-module imports.

## Test plan

`modules/auth/tests/test_login_console_delegation.py`: two partners get
different tenants; same partner reuses one tenant; existing unstamped user is
re-stamped; missing partner denied; disabled user creates no tenant.
`modules/auth/tests/test_tenant_scoped_admin.py`: list/role/delete are tenant-scoped, legacy rows stay in the legacy scope.
`tests/arch/test_reassign_default_tenant.py`: reassign tool dry-run/apply counts.

## Verification

`make check`, `make sec`.

## Rollout

Deploy `voiceai-engine`. Existing `default` data disappears from partner views
until the operator runs the reassign tool for its owning partner. Rollback:
revert the commit; users re-resolve to the default tenant on next login.

## Burn-down

None. `# TODO(spec-0083)`: retire `reassign_default_tenant.py` after the one-time move.
