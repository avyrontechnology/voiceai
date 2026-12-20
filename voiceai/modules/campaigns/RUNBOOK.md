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
