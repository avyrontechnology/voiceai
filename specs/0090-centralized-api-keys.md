# Spec 0090: centralized-api-keys

> Status: DRAFT for architect pass. Cross-repo (console-core, talko, voiceai, obotaai-ui).
> Nothing here is implemented. Facts in "Current state" were read from code on 2026-12-21;
> items marked **(assumed)** were inferred and must be confirmed before build.

## Goal

A partner today needs to know which of three key systems to use, and revoking or auditing a
key means visiting up to three places. Make **console-core the single place keys are created,
listed, rotated and revoked**, keep Talko and the OtobaAI engine validating locally (speed and
independence), and remove the need for a partner to paste a Talko key into OtobaAI at all:
"Connect Talko" becomes one button that uses the partner's existing login.

## Current state (verified in code)

| System | Key | Storage | Validation | Rate limit |
|---|---|---|---|---|
| console-core | 64-hex `token_hex(32)`, table `console_api_keys` (`partner_id`, `scopes`, `expires_at`, `is_active`) | **plaintext** `key` column | `ValidateApiKey` gRPC (`components/api_key/rpc.py`) and `middlewares/authentication.py` | none seen |
| talko | `tkp_live_<urlsafe32>`, collection per `partner_auth` | SHA-256 hash + display prefix | local, `TalkoPartnerApiKeyService.validate_and_get_partner`; legacy keys fall through to console-core gRPC with Redis cache `api_key:{key}` | 120 req / 60 s / partner, fails open |
| voiceai | scoped Bearer key (`platform/auth.py::_principal_from_api_key`) | hash (`key_hash`), prefix, `expires_at`, `scopes` | local store lookup by hash | n/a |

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
- Removing Talko's local validation or Redis cache. Central ownership, local enforcement.
- Billing, DID assignment, campaigns behaviour.
- A key-management UI redesign beyond "list / create / revoke" in console-core-ui.

## Design

**One issuer, many verifiers.** console-core owns the key record. Verifiers (Talko, voiceai) keep a
local, hashed, read-only copy and validate without a network hop on the hot path.

1. **Key format (new keys):** `ck_<env>_<id>_<secret>`; `<id>` is a short public key id,
   `<secret>` 32 bytes urlsafe. Only `sha256(secret)` is stored. The prefix lets any verifier route
   unambiguously and lets logs show `ck_live_<id>` safely. `tkp_live_*` and 64-hex keys remain
   valid (see Migration) so nothing breaks on day one.
2. **Record (console-core):** `id`, `partner_id`, `key_hash`, `key_prefix`, `label`, `scopes[]`
   (e.g. `talko:*`, `obotaai:*`), `audiences[]` (`talko`, `obotaai`), `expires_at`, `is_active`,
   `revoked_at`, `created_by`, `last_used_at`, `legacy_kind` (`console`|`talko`|null).
3. **Distribution:** console-core publishes `api_key.{created,revoked,rotated}` events (Redis
   stream, at-least-once). Each verifier consumes them into its own hash index and also does a
   **periodic full reconcile** (every 5 min) so a missed event self-heals. Verifier checks local
   index only; **revocation latency target ≤ 5 s** (event) and ≤ 5 min (worst case, reconcile).
   If the index is cold, fall back to one `ValidateApiKey` gRPC and cache the answer 60 s.
4. **Scopes and audience are enforced by the verifier**, not trusted from the caller. A key scoped
   `talko:*` presented to the engine is rejected.
5. **Partner-linking without pasting keys:** OtobaAI "Connect Talko" calls a new engine endpoint
   `POST /talko/partners/link` with the user's session. The engine asks console-core (service
   credential, mTLS or signed internal token) for a **short-lived, `talko`-audience key for that
   user's partner**, stores it as today, and fetches DIDs. The partner pastes nothing. Rotation is
   automatic (re-issue before `expires_at`); the existing paste flow stays as an "advanced" path.
   The engine must verify the session's `partner_id` itself; the client never supplies it.
6. **Rate limits:** per `(partner_id, audience)` keep Talko's 120/60 s default, configurable per key;
   keep fail-open only for the Redis outage case, and log+alert it.

## Interface contracts

console-core (owner of new routes; files under `src/components/api_key/`):
- `POST /console-service/v1/api-keys` `{label, scopes[], audiences[], expires_in_days?}` →
  `{id, key (shown once), key_prefix, ...}`. Requires `console:api_key.write` for own partner.
- `GET /console-service/v1/api-keys` (own partner; superadmin may filter) — never returns secrets.
- `POST /console-service/v1/api-keys/{id}/rotate`, `DELETE /.../{id}` (revoke; soft).
- gRPC `ValidateApiKey` unchanged; add `ListActiveKeyHashes(since)` for reconcile.
- Event schema `api_key.v1`: `{event, id, partner_id, key_hash, key_prefix, scopes, audiences, expires_at}`.
  Hashes only, never raw keys.
- Internal: `POST /internal/api-keys/issue-for-link` (service-to-service only) for design item 5.

talko: `src/middlewares/authentication.py` gains a third branch for `ck_*` keys that reads the local
index; `partner_auth` repository gets the synced index; existing branches untouched.
voiceai: `voiceai/platform/auth.py` accepts `ck_*` for `obotaai` audience; new
`POST /talko/partners/link` under `voiceai/modules/voice/` (exact files fixed in the architect pass).
obotaai-ui: Numbers page "Connect Talko" becomes one button + progress; paste form moves under
"Advanced".

## Data model

- console-core: Alembic migration adds columns to `console_api_keys` (`key_hash`, `key_prefix`,
  `label`, `audiences`, `revoked_at`, `last_used_at`, `legacy_kind`) and a unique index on `key_hash`.
  Backfill: for each existing row set `key_hash=sha256(key)`, `key_prefix=key[:6]`; **null out
  `key` only after phase 2 is verified** (one-way, so take a DB dump first).
- talko: `partner_api_key_index` (hash, partner_id, scopes, audiences, expires_at, is_active,
  source_event_id). Existing `partner_api_key` collection retained; its rows are mirrored into
  console-core (see Migration), then become read-only.
- voiceai: reuse the existing key store; add `audience` and `source=central` fields.

## Security notes

- Hash-only storage everywhere; raw key shown once. Remove plaintext `key` and the 10-char log line
  (`repositories.py:validate_api_key`) in phase 2.
- Constant-time compare on hash; never log raw keys or full hashes (prefix only).
- Event channel is internal-network only, authenticated; events carry no secrets.
- Link flow: service-to-service credential comes from env (`core.environment`), never from the UI;
  issue only for the caller's own partner; short TTL (default 30 days, auto-rotated); audit-log every
  issue/revoke with actor and partner.
- Revocation is the key property: tested end to end (revoke in console-core → rejected by Talko and
  voiceai within the latency target).
- Rate limit and brute-force: 401s are rate-limited per source IP; verifier never reveals whether a
  key id exists.
- SSRF: engine→console-core and engine→Talko calls use `is_safe_outbound_url` + timeouts.
- PII: identifiers (partner_id, key id) at INFO only.

## Architecture delta

New trust boundary: console-core → (event stream) → Talko and voiceai verifiers, plus the
engine→console-core issue-for-link call. An archify diagram under `docs/architecture/` is required
before implementation; not yet drawn.

## Migration and rollout (phased, each phase shippable alone)

0. **Decisions needed from the owner** (blocking): see Open questions.
1. **Additive.** Ship console-core API + events + verifier branches for `ck_*`. No existing key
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
- talko / voiceai: verifier tests with a fake index (valid, revoked, expired, wrong audience, wrong
  scope, cold index fallback, missed-event reconcile).
- Contract test: one fixture of `api_key.v1` consumed by all three codebases.
- End-to-end (offline, docker compose): create → use on Talko and engine → revoke → both reject
  within target; link flow issues a key only for the caller's own partner (negative test: forged
  partner id rejected).
- Load: verifier hot path adds no network call (assert by test); reconcile of 100k keys completes
  within its window.
- UI: Connect Talko one-button states (loading, success with N numbers, no DIDs, failure).
- Coverage ≥ 85% on touched modules.

## Verification

```sh
make check
make sec
```
console-core: `poetry run pytest`; talko: `venv/bin/python -m pytest`; obotaai-ui:
`npm run lint && npx tsc --noEmit && npm test`. Plus the end-to-end revoke-latency test above.

## Open questions (need an owner decision)

1. Is Talko's independence from console-core a hard requirement (outage tolerance)? The design
   assumes yes; if no, drop the local index and verify via gRPC with cache.
2. May the engine hold a service credential to console-core's issue endpoint? If not, the link flow
   needs a user-delegated token instead.
3. Should engine per-user scoped keys be mirrored into the central registry (phase 3 scope) or stay
   fully separate?
4. Key lifetime for auto-issued link keys (proposed 30 days, auto-rotated).
5. Is any external customer already integrated with `tkp_live_` or 64-hex keys? Their raw values
   must never change; confirm no one relies on the plaintext console column.
6. Rate-limit values per audience **(assumed)** keep today's 120/min; confirm.

## Burn-down

- [ ] Architect pass on this spec; answer open questions
- [ ] archify diagram of the new boundary
- [ ] Phase 1 console-core API + events
- [ ] Phase 1 verifier branches (talko, voiceai) behind flag
- [ ] Phase 2 mirror job, then plaintext drop (after dump)
- [ ] Phase 3 link endpoint + one-button UI
- [ ] Phase 4 management cut-over
- [ ] Phase 5 retire legacy creation
