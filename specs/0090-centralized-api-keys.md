# Spec 0090: centralized-api-keys

> Status: DRAFT, owner decisions recorded 2026-12-21 (see "Decisions"). Needs architect pass. Cross-repo (console-core, talko, voiceai, obotaai-ui).
> Nothing here is implemented. Facts in "Current state" were read from code on 2026-12-21;
> items marked **(assumed)** were inferred and must be confirmed before build.

## Goal

A partner today needs to know which of three key systems to use, and revoking or auditing a
key means visiting up to three places. Make **console-core the single place keys are created,
listed, rotated and revoked**, have Talko validate by asking console-core on every request, keep the OtobaAI engine
validating its own keys locally with a view-only mirror in the registry, and remove the need for a partner to paste a Talko key into OtobaAI at all:
"Connect Talko" becomes one button that uses the partner's existing login.

## Current state (verified in code)

| System | Key | Storage | Validation | Rate limit |
|---|---|---|---|---|
| console-core | 64-hex `token_hex(32)`, table `console_api_keys` (`partner_id`, `scopes`, `expires_at`, `is_active`) | **plaintext** `key` column | `ValidateApiKey` gRPC (`components/api_key/rpc.py`) and `middlewares/authentication.py` | none seen |
| talko | `tkp_live_<urlsafe32>`, collection per `partner_auth` | SHA-256 hash + display prefix | local, `TalkoPartnerApiKeyService.validate_and_get_partner`; legacy keys fall through to console-core gRPC with Redis cache `api_key:{key}` | 120 req / 60 s / partner, fails open |
| voiceai | scoped Bearer key (`platform/auth.py::_principal_from_api_key`) | hash (`key_hash`), prefix, `expires_at`, `scopes` | local store lookup by hash | n/a |

Correction (2026-12-21, after reading console-core): create / list / revoke endpoints with
per-key scopes, description and expiry **already exist** (`/api_keys`, permission-gated), so phase 1
is hash columns, audiences, events and the `ck_` format, not a new API. Also found: the gRPC
`ValidateApiKey` response returns the raw key, and it used to log the whole rejected key (fixed in
console-core `feat/api-key-hash-columns`).

Related: login is already central (`TALKO_CENTRAL_LOGIN=true`); keys were not moved with it.
OtobaAI's "Connect Talko" (`/talko/partners/connect`) takes a pasted `tkp_live_` key and stores it
(`key_hint` only is ever shown back).

Problems: (1) three formats, three revocation points; (2) console-core stores keys in plaintext
and logs the first 10 characters on validate; (3) a key valid in one system is unknown in another;
(4) a partner must create a key in Talko and paste it into OtobaAI.

## Non-goals

- Replacing user login/sessions (already central).
- Changing the engine's per-user scoped keys into partner keys. Those stay user-owned; this spec only
  makes their **registry and revocation** visible centrally (phase 3).
- Removing Talko's own `tkp_live_` validation. Central ownership; Talko enforces locally for its own keys.
- Billing, DID assignment, campaigns behaviour.
- A key-management UI redesign beyond "list / create / revoke" in console-core-ui.

## Design

**One issuer, one authority for Talko.** console-core owns the key record. Talko validates by asking
console-core (gRPC `ValidateApiKey`), on every request (there is no cache; see item 3). The engine keeps validating
its own `sk_live_` keys locally; those are mirrored into the registry view-only.

1. **Key format (new keys):** `ck_<env>_<id>_<secret>`; `<id>` is a short public key id,
   `<secret>` 32 bytes urlsafe. Only `sha256(secret)` is stored. The prefix lets any verifier route
   unambiguously and lets logs show `ck_live_<id>` safely. `tkp_live_*` and 64-hex keys remain
   valid (see Migration) so nothing breaks on day one.
2. **Record (console-core):** `id`, `partner_id`, `key_hash`, `key_prefix`, `label`, `scopes[]`
   (e.g. `talko:*`, `obotaai:*`), `audiences[]` (`talko`, `obotaai`), `expires_at`, `is_active`,
   `revoked_at`, `created_by`, `last_used_at`, `legacy_kind` (`console`|`talko`|null).
3. **Validation (decision 1: Talko asks console-core):** Talko calls `ValidateApiKey` on every
   request. **Verified 2026-12-21: there is no key cache today.** Talko reads `api_key:{key}` from the
   shared `console-redis`, but nothing in Talko or console-core ever writes it (0 matching entries on the
   server; history: only the read exists). So revocation in console-core already takes effect on the
   next Talko request and **no invalidation event is needed**. If latency ever requires a cache, it must
   be keyed by `sha256(key)` (never the raw key) with a short TTL, and only then add an
   `api_key.revoked` event to drop entries; that is deliberately not built now.
   **Consequence to accept:** console-core is on Talko's call path for every request, so if it is down
   Talko cannot validate keys. Mitigations: alert on gRPC errors; an availability target (proposed
   99.9%) for console-core. No stale-on-error serving unless the owner later asks for it.
   The engine's own keys stay local; they are mirrored to console-core view-only (item 7).

4. **Scopes and audience are enforced by the verifier**, not trusted from the caller. A key scoped
   `talko:*` presented to the engine is rejected.
5. **Partner-linking without pasting keys:** OtobaAI "Connect Talko" calls a new engine endpoint
   `POST /talko/partners/link` with the user's session. The engine asks console-core (service
   credential, mTLS or signed internal token) for a **short-lived, `talko`-audience key for that
   user's partner**, stores it as today, and fetches DIDs. The partner pastes nothing. Rotation is
   automatic (re-issue before `expires_at`); the existing paste flow stays as an "advanced" path.
   The engine must verify the session's `partner_id` itself; the client never supplies it.
7. **Engine key mirror (decision 3):** on create/revoke the engine posts a hash-only record
   (`source=engine`, `legacy_kind=engine`) to console-core so one list shows every key. console-core
   can request revocation, which the engine applies, but never validates these keys itself.
6. **Rate limits:** per `(partner_id, audience)` keep Talko's 120/60 s default, configurable per key;
   keep fail-open only for the Redis outage case, and log+alert it.

## Interface contracts

console-core (owner of new routes; files under `src/components/api_key/`):
- `POST /console-service/v1/api-keys` `{label, scopes[], audiences[], expires_in_days?}` →
  `{id, key (shown once), key_prefix, ...}`. Requires `console:api_key.write` for own partner.
- `GET /console-service/v1/api-keys` (own partner; superadmin may filter) — never returns secrets.
- `POST /console-service/v1/api-keys/{id}/rotate`, `DELETE /.../{id}` (revoke; soft).
- gRPC `ValidateApiKey` extended to return `audiences`, `scopes`, `expires_at` (backward compatible).
- `POST /internal/api-keys/mirror` (engine only): hash-only upsert/revoke of engine keys.
- Event schema `api_key.v1`: `{event, id, partner_id, key_hash, key_prefix, scopes, audiences, expires_at}`.
  Hashes only, never raw keys.
- Internal: `POST /internal/api-keys/issue-for-link` (service-to-service only) for design item 5.

talko: `src/middlewares/authentication.py` gains a third branch for `ck_*` keys that calls
`ValidateApiKey` per request; existing branches untouched; no local index, no cache.
voiceai: `voiceai/platform/auth.py` accepts `ck_*` for `obotaai` audience; new
`POST /talko/partners/link` under `voiceai/modules/voice/` (exact files fixed in the architect pass).
obotaai-ui: Numbers page "Connect Talko" becomes one button + progress; paste form moves under
"Advanced".

## Data model

- console-core: Alembic migration adds columns to `console_api_keys` (`key_hash`, `key_prefix`,
  `label`, `audiences`, `revoked_at`, `last_used_at`, `legacy_kind`) and a unique index on `key_hash`.
  Backfill: for each existing row set `key_hash=sha256(key)`, `key_prefix=key[:6]`; **null out
  `key` only after phase 2 is verified** (one-way, so take a DB dump first).
- talko: no new collection. Existing `partner_api_key` rows are mirrored into console-core (see
  Migration), then become read-only.
- voiceai: reuse the existing key store; add `audience` and `source=central` fields.

## Security notes

- Hash-only storage everywhere; raw key shown once. Remove plaintext `key` and the 10-char log line
  (`repositories.py:validate_api_key`) in phase 2.
- Constant-time compare on hash; never log raw keys or full hashes (prefix only).
- Link flow: service-to-service credential comes from env (`core.environment`), never from the UI;
  issue only for the caller's own partner; short TTL (30 days, auto-rotated); audit-log every
  issue/revoke with actor and partner.
- Revocation is the key property: tested end to end (revoke in console-core → rejected by Talko
  on the next request; engine keys follow the engine's own revoke).
- Rate limit and brute-force: 401s are rate-limited per source IP; verifier never reveals whether a
  key id exists.
- SSRF: engine→console-core and engine→Talko calls use `is_safe_outbound_url` + timeouts.
- PII: identifiers (partner_id, key id) at INFO only.

## Architecture delta

New trust boundary: Talko→console-core on every request (availability dependency), plus
the engine→console-core issue-for-link and mirror calls. An archify diagram under `docs/architecture/` is required
before implementation; not yet drawn.

## Migration and rollout (phased, each phase shippable alone)

0. **Decisions needed from the owner** (blocking): see Open questions.
1. **Additive.** Ship console-core API + events + Talko/engine branches for `ck_*`. No existing key
   changes. Feature flag `CENTRAL_KEYS` per verifier, default off.
2. **Mirror legacy.** One-off job copies Talko `tkp_live_` hashes and console 64-hex keys into the
   central table (`legacy_kind` set). Existing keys keep working unchanged (same raw value, hash
   already known for Talko; console hash computed). Then drop plaintext `key`.
3. **Link flow + UI.** Engine `link` endpoint, one-button UI, automatic rotation. Paste flow demoted.
4. **Cut over management.** console-core-ui becomes the only place to create/revoke. Talko's own
   create/revoke endpoints return 410 with a pointer; reads stay for one release.
5. **Retire** legacy-format creation (not validation) and the Redis `api_key:{key}` path once
   usage metrics show no legacy traffic for 30 days.

Rollback per phase: flip the flag off (verifiers fall back to existing paths); migrations are
additive until the plaintext drop, which is gated behind a verified dump.

## Test plan

- console-core: service/repository unit tests (create/rotate/revoke/expiry/scope), event emission,
  migration backfill test on a copy of real-shaped data.
- talko / voiceai: verifier tests (valid, revoked, expired, wrong audience, wrong scope, audience match/mismatch,
  console-core unreachable → key rejected).
- Contract test: one fixture of `api_key.v1` consumed by all three codebases.
- End-to-end (offline, docker compose): create → use on Talko and engine → revoke → both reject
  within target; link flow issues a key only for the caller's own partner (negative test: forged
  partner id rejected).
- Load: gRPC `ValidateApiKey` latency measured and console-core load at expected Talko request volume checked.
- UI: Connect Talko one-button states (loading, success with N numbers, no DIDs, failure).
- Coverage ≥ 85% on touched modules.

## Verification

```sh
make check
make sec
```
console-core: `poetry run pytest`; talko: `venv/bin/python -m pytest`; obotaai-ui:
`npm run lint && npx tsc --noEmit && npm test`. Plus the end-to-end revoke-latency test above.

## Plan A/B findings (2026-12-21, live inventory)

**Inventory.** console-core: 3 keys (one each for Console Default, Furious Bear, TEST), none with expiry.
Talko `partner_api_keys` (Atlas): **0 keys**, so there is nothing to migrate from Talko. Engine: 6+ `sk_live_`
keys (e.g. `talko-relay`, used by Talko as `VOICEAI_API_KEY`), stored with a different hash, so they must be
rotated, not imported (plan C).

**Talko does not enforce scopes for API keys today.** `TalkoPermissionDependency` returns early for any
API-key caller ("Bypassing user-permission check"), so every key can call every route. Centralizing scopes
therefore requires Talko to start enforcing them.

**Scope catalog (decision A1).** Scopes are console-core permission slugs, the same strings Talko derives per
route: `talko:<route_name>` (from `TalkoServiceName.APP_NAME + ":" + route_name`), `obotaai:*` catalog slugs, and
the engine's literal bridge scopes (`platform:read`, `calls:write`, ...). Wildcards: `*` and `<service>:*`.
console-core already validates requested scopes against this catalog on key creation.

**Enforcement policy (decision A2).** Keys that name their products (`audiences`) are scope-enforced and fail
closed (no scopes = no access). Legacy keys (no audiences) keep today's behavior until rotated, so nothing
in use changes on deploy. Enforcement is built in Talko (`key_scope_allows`); the engine already enforces
scopes through `Principal.effective_scopes()`.

**Who may create keys (decision A3).** Unchanged: console-core permissions `console:create_api_key`,
`console:list_api_keys`, `console:revoke_api_key`. Maximum expiry policy is still to be decided by the owner.

**Plan B status.** Talko's own `tkp_live_` issuance has no keys to migrate; its create/revoke endpoints become
redundant once partners get `ck_` keys from console-core and should be deprecated in the next step (410 with a
pointer), not before the console-core UI can create keys.

## Decisions (owner, 2026-12-21)

1. Talko asks console-core each time (no cache today; add a hash-keyed short-TTL cache only if latency demands it). Talko independence from console-core is **not**
   required. This makes console-core a hard dependency of Talko calls; see design item 3.
2. The engine may hold a service credential to console-core, in server env only.
3. Engine `sk_live_` keys are mirrored into the central registry, view-only.
4. Auto-created link keys live 30 days and rotate automatically.

## Still open

- Is any external customer already integrated with `tkp_live_` or 64-hex keys? Their raw values must
  never change; confirm no one relies on the plaintext console column.
- Rate-limit values per audience **(assumed)** keep today's 120/min; confirm.
- The console-core availability target (99.9%) is a proposal, not measured.

## Burn-down

- [ ] Architect pass on this spec; close the remaining open items
- [ ] archify diagram of the new boundary
- [ ] Phase 1 console-core API + events
- [x] Phase 1 Talko audience check and engine audience check (branches pushed, not merged)
- [x] Engine key mirror (flagged off, branches pushed, not merged)
- [x] ~~Cache invalidation event~~ not needed: no cache exists (see design item 3)
- [ ] Phase 2 mirror job, then plaintext drop (after dump)
- [ ] Phase 3 link endpoint + one-button UI
- [ ] Phase 4 management cut-over
- [ ] Phase 5 retire legacy creation
