# Spec 0084: campaigns-core (Campaigns v2, Phase 1)

> Source of truth for design: `docs/plans/campaigns-v2-plan.md` (sections 3, 5, 9). Phase 0 (billing
> foundation) is merged in console-core. This spec is Phase 1 only: no outcomes, billing, retry or
> compliance logic yet (Phases 2-5), but the ports for them exist so they plug in without core changes.

## Goal

Add `voiceai/modules/campaigns/`: a new campaign product surface that can hold millions of recipients,
dial them from a dedicated sharded worker with exactly-once dial semantics, and be paused, resumed and
stopped safely. Legacy `platform/` batches are left untouched. Everything ships behind a per-partner
flag (`campaigns_v2_enabled`, default off) so nothing changes for anyone until switched on.

## Non-goals

- Outcome ingestion, reconciler, charging (Phase 2); retry/backoff (3); DNC/timezone/consent (4);
  fair-share caps and line pooling beyond a simple per-campaign concurrency cap (5); analytics (6); UI (7).
- Any change to legacy `/batches`, `platform/`, or the legacy engine.
- Real Talko dialing in tests: the `DialProvider` has a `FakeTrunk` adapter; the Talko adapter is a thin
  wrapper added here but exercised only against the fake in CI.

## Interface contracts

Owning module: `voiceai/modules/campaigns/` (registered in `voiceai/modules/__init__.py`, rendered to
`docs/OWNERSHIP.md`). Standard layout: `constants.py models.py schemas.py repository.py service.py
controller.py errors.py CONTRACT.md README.md RUNBOOK.md tests/`, plus:

- `core/` (pure logic, imports only ports): `states.py` (transition tables), `scheduler.py` (claim
  planning, shard math), `eta.py`, `ingest.py` (chunk parser/validator).
- `ports.py`: `DialProvider`, `RecipientStore`, `AttemptStore`, `UploadStore`, `Clock`, `IdGenerator`,
  `BillingPort` (stub: `can_afford()` returns True until Phase 2), `CompliancePolicy` (stub: allow-all
  until Phase 4).
- `adapters/`: `mongo_stores.py`, `talko_dial.py`, `fake_trunk.py`, `temp_upload_store.py`.
- `worker/`: `main.py` (entry point `python -m voiceai.modules.campaigns.worker`), `shard_lease.py`
  (Redis `SET NX PX` + renewal + fencing token), `claimer.py`, `dialer.py`, `reaper.py`.

Arch test (`tests/arch/campaigns/`): `core/` and `service.py` may import only `ports`; `grpc`, talko,
console and Mongo clients only inside `adapters/`; adapters selected by settings.

### HTTP (all tenant-scoped via existing auth; flag-gated; RBAC via existing scope helpers)

Response shape from `common.responses`; pagination from `common.pagination` (cursor).

| Method | Path | Behaviour |
|---|---|---|
| POST | `/api/v1/campaigns` | create `draft` (agent, from-number pool, window, concurrency, shards) |
| GET | `/api/v1/campaigns` / `/{id}` | list / detail incl. counters and ETA |
| POST | `/api/v1/campaigns/{id}/recipients/uploads` | start resumable upload session -> `upload_id` |
| PUT | `/api/v1/campaigns/{id}/recipients/uploads/{upload_id}` | append a chunk (`Content-Range`); idempotent per offset |
| POST | `/api/v1/campaigns/{id}/recipients/uploads/{upload_id}/complete` | finish; returns accepted/duplicate/invalid counts + error-file ref |
| GET | `/api/v1/campaigns/{id}/recipients` | cursor list with status filter |
| POST | `/api/v1/campaigns/{id}/start` `/pause` `/resume` `/stop` | state transitions; illegal -> 409 |

`start` requires: at least 1 pending recipient, `campaigns_v2_enabled`, and (Phase 0 foundation) a
configured billing rate for the partner once `BillingPort` is real (Phase 2). Stub passes now.

## Data model

Collections added to `database.constants.Collections`; all inherit `BaseFields`, soft delete.

- `campaigns`: `campaign_id`, tenant, `name`, `agent_id`, `status`, `version`, `shards` (stored per
  campaign), `max_concurrency`, `window{start,end,tz}`, `from_numbers[]`, counters per status (`$inc`
  per shard doc, rolled up), timestamps.
- `campaign_recipients`: `recipient_id`, `campaign_id`, `phone_e164`, `variables`, `shard`
  (stable hash of `recipient_id` mod campaign `shards`), `status`, `attempt_count`, `queue_at` (set only
  while claimable), `lease_token`, `lease_until`, `version`.
  Indexes: partial `{campaign_id, shard, queue_at}` where `status=pending`; unique
  `{campaign_id, phone_e164}`; `{campaign_id, status}`; `{lease_until}` partial where `status=leased`.
- `campaign_attempts`: `attempt_id`, `recipient_id`, `campaign_id`, `state`
  (`reserved|dialing|accepted|unknown|failed`; later phases add answered/missed), `call_id`, `from_did`,
  `started_at`. Index `{recipient_id, started_at}`, unique `{attempt_id}`.
- `campaign_events`: append-only audit (state changes with actor).
- `campaign_uploads`: upload session, byte offset checkpoint, counts, expiry.

State machines exactly as plan 3.2. Every transition is a compare-and-set
(`find_one_and_update` / `update_many` with expected status and `version`); no read-modify-write.
Phase-1 recipient states in use: `pending, leased, dialing, awaiting_outcome, failed, skipped`
(`awaiting_outcome` is terminal-until-Phase-2 and never auto-redialed).

## Worker behaviour (must hold under kill -9)

1. Replica acquires shard leases (fencing token monotonic); only claims rows of shards it holds.
2. Claim = batched CAS (`pending -> leased` with my `lease_token`), then read back only my token.
3. Dial pipeline per plan 3.5, Phase-1 subset: re-read campaign `running` and recipient still leased by
   me; compliance/billing stubs; line slot; **write attempt `reserved` before calling the trunk**;
   one bounded try, no inline retry; accepted -> `accepted`+`call_id`, recipient `awaiting_outcome`;
   definite rejection -> `failed`; timeout/crash/unknown -> `unknown`, recipient `awaiting_outcome`
   and **never redialed**.
4. Reaper: `leased` past `lease_until` -> `pending`; `dialing` with no `call_id` after grace ->
   attempt `unknown`, recipient `awaiting_outcome`.
5. Pause/stop observed within ~2 s (re-read before each dial). Graceful shutdown releases leases.
6. Tasks run with `TaskRegistry.start(..., tenant=<campaign tenant>)`.

Capacity is configuration: `CAMPAIGN_SHARDS`, `CAMPAIGN_CLAIM_BATCH`, `CAMPAIGN_MAX_CONCURRENCY`,
lease TTLs in `core.environment` settings; per-campaign overrides stored on the campaign.

## Security notes

- Tenant isolation: every repository query carries the tenant filter; shard workers set the tenant
  context from the campaign document, never from request input. Cross-tenant test required.
- Uploads: size cap per chunk and per campaign, CSV injection stripped from `variables`, E.164
  validation (reject, count, write to a capped error file), PII (phone numbers) never logged;
  identifiers only at INFO via `common.logger.get_logger`.
- Mutating endpoints idempotent (`Idempotency-Key` on create; transitions are CAS).
- Env only via `core.environment`; no new secrets in this phase.
- Flag `campaigns_v2_enabled` per partner; off -> 404, so the surface is invisible.

## Architecture delta

New module and a new process (`campaign-worker` compose service) that reads/writes Mongo and Redis and
calls Talko. Attach `docs/architecture/campaigns.md` diagram (validated against source paths) in the
implementation PR.

## Test plan

Offline only. Unit with DI fakes (`FakeTrunk`, fake stores, fake `Clock`); controller tests via real
app factory + `httpx` ASGI transport; Mongo-backed store tests use the repo's existing mongomock-style
fixture where it supports `find_one_and_update`/`update_many`, otherwise a real-Mongo test marked
`integration` (skipped without `CAMPAIGN_TEST_MONGO_URL`), same pattern as console-core Phase 0.

Required cases (edge-case register ids from the plan):
- concurrency: N workers x M recipients with a trunk that records calls -> **no recipient dialed twice**
  even when the worker is killed at every pipeline step (fault injection between reserve/dial/accept);
- stuck rows: killed worker's leases reaped; `dialing` without `call_id` ends `unknown`, never redialed;
- pause/stop honoured before the next dial; resume continues without duplicates;
- counters equal recomputed truth after chaos; illegal transitions -> 409;
- ingest: resume after crash at every chunk boundary; duplicate phones counted not inserted; bad rows
  go to the error file; huge-row/oversize rejected; CSV-injection stripped;
- tenant isolation on every endpoint and in the worker; flag off -> 404;
- arch test for the port boundary;
- benchmark ladder script `python -m voiceai.modules.campaigns.bench` (synthetic rungs, FakeTrunk; scripts/ is git-ignored in this repo); a rung is
  claimed only when its run passes; CI runs the 10k rung.

Coverage >= 85% on the module.

## Verification

```sh
make check
make sec
make cov   # >= 85% on voiceai/modules/campaigns
```

## Rollout

Merged dark: flag off for all partners, `campaign-worker` service defined but replicas=0 by default.
Enable per partner in staging first with `FakeTrunk`, then Talko adapter for one pilot partner.
Rollback: flip the flag off and scale the worker to 0; data is additive (new collections only), so no
migration rollback. Nothing above ~10k recipients in production until Phases 0, 2 and 4 are live.
No legacy shims are introduced.

## Burn-down

None (no shims). Follow-up specs: 0085 outcomes+billing (Phase 2, needs talko proto change),
0086 retry, 0087 compliance, 0088 throughput.
