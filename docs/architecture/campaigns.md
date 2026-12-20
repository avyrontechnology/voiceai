# Campaigns v2 topology (spec 0084)

> Hand-written, source-cited diagram. It is **not** an archify output and carries no provenance
> receipt (the archify tool is not installed where this was written); regenerate it with archify
> before relying on it as a validated artifact.

```mermaid
flowchart LR
  UI[Client] -->|/api/v1/campaigns| API[voiceai-app<br/>modules/campaigns/controller.py]
  API --> SVC[CampaignsService<br/>service.py]
  SVC -->|ports| REPO[CampaignsRepository<br/>repository.py]
  REPO --> MONGO[(MongoDB<br/>campaigns, campaign_recipients,<br/>campaign_attempts, campaign_events,<br/>campaign_uploads)]
  subgraph W[campaign-worker replicas — docker-compose profile "campaigns"]
    LOOP[WorkerLoop<br/>worker/loop.py] --> CL[Claimer<br/>worker/claimer.py]
    LOOP --> DI[Dialer<br/>worker/dialer.py]
    LOOP --> RP[Reaper<br/>worker/reaper.py]
  end
  CL -->|shard leases + fencing| REDIS[(Redis<br/>adapters/redis_lease.py)]
  CL -->|batched CAS claim| MONGO
  DI -->|attempt written BEFORE call| MONGO
  DI -->|DialProvider port| TRUNK[FakeTrunk only<br/>real Talko adapter: spec 0085]
  RP --> MONGO
```

Trust boundaries: the API derives the tenant only from the authenticated principal
(`controller.py::_require_scope`) and answers 404 for foreign or flag-disabled campaigns;
the worker reads each campaign's tenant from its own document, never from request input.
Ports (`ports.py`) are the only things the core (`core/`, `service.py`, `worker/`) imports;
`adapters/` hold the Mongo, Redis, memory and system implementations.
