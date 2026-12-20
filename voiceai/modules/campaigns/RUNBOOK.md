# campaigns RUNBOOK

- **Enable for a tenant:** set `CAMPAIGNS_V2_TENANTS=<tenant_id>[,<tenant_id>]` (or `*`), restart the API.
- **Disable (rollback):** unset it. Routes go back to 404; data is additive (new collections only).
- **503 `dependency_unavailable`:** the deployment's durable campaign store is not wired yet; do not enable
  the flag on that environment.
- **Stuck recipients:** `leased`/`dialing` rows are recovered by the reaper (`worker/reaper.py`);
  `awaiting_outcome` rows are intentionally never redialed.
