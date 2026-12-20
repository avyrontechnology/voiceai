# Spec 0089: campaigns outcomes and honest reporting (Campaigns v2, Phase 6)

> Design source: plan section 11 and Phase 6 exit criterion "report totals equal raw attempt counts exactly".

## Behaviour
- **Raw fields kept** on every resolved attempt: `raw_status`, `hangup_cause`, `hangup_by`, `total_seconds`,
  `talk_seconds`, `recording_url` (https only, <= 1024 chars; every text field capped at 256). Classification is a
  versioned pure function over them, so a wrong rule costs a recomputation, not a redial.
- **Disposition v1** (`core/disposition.py`, analytics only; never affects billing or retries):
  `answered` (talk >= 3 s), `answered_short`, `busy`, `no_answer`, `unreachable`, `rejected`, `failed`,
  `failed_trunk` / `rejected` (set at dial time from the trunk's answer), `unknown`, `in_flight`.
  Voicemail detection is **not** included (no verified carrier signal).
- **Report** `GET /api/v1/campaigns/{id}/report` (`platform:read`): recipients by status (exact scan, not counters),
  attempts by state / disposition / billing from one aggregation, talk seconds, and rates that always show numerator
  and denominator (`value` is null when the denominator is 0, never a made-up 0). Rates exclude unresolved attempts,
  which are reported separately. `checks` prove `attempts == sum(states) == sum(dispositions)` and
  `recipients == sum(statuses)`; `consistent` is the AND of them.
- **Timeline** `GET /api/v1/campaigns/{id}/recipients/{rid}/timeline`: the recipient plus every attempt (state,
  disposition, times, talk/total seconds, billing state, hangup cause, recording link for replay). A recipient of
  another campaign answers 404.
- Cost: the report scans recipients once (ground truth) and aggregates attempts once; it is an on-demand call, not
  polled. For 10M-row campaigns prefer the counters endpoint and run the report off-peak.

## Not in this phase
Optional LLM dispositions, voicemail heuristic, CSV export of the report, call-audio proxying (the link is the
carrier's), cross-campaign dashboards.

## Tests
Disposition table (12 cases); detail sanitising (https-only recordings, caps); rate/denominator semantics; report
consistency and its failure mode; report totals equal raw attempt rows in a mixed run; timeline content; tenant and
campaign isolation; dial-time dispositions; store contract (memory + Mongo) for the summary and history queries; HTTP
routes.

## Rollout
Dark behind `CAMPAIGNS_V2_TENANTS`. Additive attempt fields and one index. Rollback: redeploy previous build.
