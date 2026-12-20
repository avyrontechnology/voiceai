# campaigns

Campaigns v2 core (spec 0084). `core/` is pure logic, `worker/` the claim/dial/reap loop, `adapters/` the
in-memory and system implementations of the ports. Durable Mongo/Redis adapters and the `campaign-worker`
entry point are the next step; until then non-memory deployments answer 503 for flagged tenants.

Run the module tests: `.venv/bin/python -m pytest voiceai/modules/campaigns`.
