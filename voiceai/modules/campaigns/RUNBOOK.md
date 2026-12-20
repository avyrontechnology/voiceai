# campaigns RUNBOOK

- **Enable for a tenant:** set `CAMPAIGNS_V2_TENANTS=<tenant_id>[,<tenant_id>]` (or `*`), restart the API.
- **Disable (rollback):** unset it. Routes go back to 404; data is additive (new collections only).
- **503 `dependency_unavailable`:** the deployment's durable campaign store is not wired yet; do not enable
  the flag on that environment.
- **Stuck recipients:** `leased`/`dialing` rows are recovered by the reaper (`worker/reaper.py`);
  `awaiting_outcome` rows are intentionally never redialed.

## Outcomes and billing (spec 0085)

- Real dialing: `CAMPAIGN_DIAL_PROVIDER=talko` + `TALKO_GRPC_HOST`. Every call carries `external_ref=<attempt_id>`.
- Register voiceai's `POST /api/v1/campaigns/outcomes` as the partner's Talko webhook; put the signing secret in
  `CAMPAIGN_OUTCOME_SECRETS` (comma-separate to rotate). 401 = signature/secret/clock skew; 503 = dial still in flight (Talko retries).
- Stuck money: attempts with `billing_state=pending` are retried by the worker every ~30 ticks; `failed` means console-core
  refused (no wallet / insufficient balance) and is never retried: fix the wallet, then flip it back to `pending` by hand.
- `unknown` attempts are never redialed; a late webhook still resolves them.

## Compliance (spec 0087)

- DNC: `POST /api/v1/campaigns/dnc {"phones": [...]}`; effective at the next dial decision, including recipients already queued.
- A recipient `skipped` with `skip_reason` = `consent` / `unsupported_country` / `no_calling_window`, or `dnc`, was withheld on purpose.
- Many `pending` recipients with a future `queue_at` after hours is normal (window deferral); the campaign resumes at opening time.
- Change a rule: ship a new `policies/<pack>.json` and bump `DEFAULT_POLICY_PACK`; no logic change.

## Throughput (spec 0088)

- Campaign "slow": check its in-flight count against `max_concurrency` first (calls awaiting outcomes hold slots), then the
  partner total against `CAMPAIGN_PARTNER_MAX_CONCURRENCY`, then lines (`CAMPAIGN_LINE_CAPACITY` per DID).
- Many `pending` recipients with `queue_at` a few seconds ahead and `attempt_count` 0 = waiting for a line or breaker cooldown.
- A stuck `accepted` attempt keeps a slot until its webhook or the reconciler resolves it (see Outcomes).

## Reporting (spec 0089)

- `consistent: false` in a report means stored data disagrees with itself: stop and compare `attempts.by_state` to the raw rows
  before trusting any rate. `attempts.unresolved` is calls with no outcome yet (accepted/unknown/reserved).
- Re-run dispositions after a rule change by recomputing from the stored raw fields (`disposition_version` marks the rule set).
