# Spec 0086: campaigns retry engine (Campaigns v2, Phase 3)

> Design source: `docs/plans/campaigns-v2-plan.md` (E-15..E-18). Builds on 0084 and 0085. voiceai only; no cross-repo change.

## Goal
A missed call is retried per the campaign's policy; an answered call is never retried; the cap is respected; an
ambiguous (`unknown`) outcome is never retried automatically.

## Interface
- `Campaign` (and `CampaignCreate`/`CampaignView`): `max_attempts` (1-10, default 3), `retry_delay_seconds`
  (60-86400, default 1800), `retry_max_delay_seconds` (60-86400, default 86400). Stored per campaign so changing
  defaults never alters a running campaign.
- `core/retry.py`: `retry_delay` = `retry_delay_seconds * 2^(attempts_used-1)`, +-20% jitter, hard-capped at
  `retry_max_delay_seconds`; `park_for_retry` does the one CAS to `pending` (future `queue_at`) or `exhausted`.
- Retryable: outcome `missed` (no answer / busy / answered with zero talk time) and trunk rejections in
  `RETRYABLE_REJECTIONS`. Not retryable: `answered`, outcome `failed`, rejections `auth|invalid|forbidden`, `unknown`.

## Decisions
- A recipient waiting for retry is `pending` with a future `queue_at`, not `retry_wait`: the claim index, rollup
  counters, completion check and drift repair all keep working unchanged. "Retrying" is derived
  (`pending` and `attempt_count > 0`). The `retry_wait` status stays in the enum, unused.
- Every dial consumes an attempt, including retryable trunk rejections. Plan E-17 wanted outages not to consume
  attempts; that needs the circuit breaker and ships with Phase 5 (throughput). Until then a trunk outage can
  exhaust attempts, which is the safe direction (bounded, never an infinite redial loop).
- Retry timing ignores calling hours; Phase 4 (compliance) gates every dial, retries included.

## Tests
Backoff math (doubling, jitter bounds, cap), missed -> retried after the delay and not claimable before it, cap ->
`exhausted`, answered/failed final, retryable vs hard rejection, benchmark rung still passes.

## Rollout
Dark behind `CAMPAIGNS_V2_TENANTS`; additive fields with defaults, no migration. Rollback: redeploy previous build.
