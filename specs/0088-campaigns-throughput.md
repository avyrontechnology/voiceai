# Spec 0088: campaigns throughput (Campaigns v2, Phase 5)

> Design source: plan E-17, E-20, E-21. voiceai only.

## Goal
No campaign starves another, no partner exceeds its concurrency, no line exceeds its channel capacity, and a
failing trunk is protected instead of hammered.

## Behaviour
- **In-flight, not per-tick.** A call holds a slot from `reserved` until its outcome (`accepted` still holds).
  `AttemptStore.count_in_flight(campaign|partner|from_did)` (indexed in Mongo, O(1) counters in memory).
- **Per-campaign cap** = `max_concurrency` minus its in-flight calls.
- **Per-partner cap** (`CAMPAIGN_PARTNER_MAX_CONCURRENCY`, default 200) is split across the partner's running
  campaigns by water-filling: equal shares, bounded by each campaign's room, remainder rotated every tick. A 5-row
  campaign next to a 100k one gets its share immediately.
- **Replica share.** A replica only dispatches `ceil(room * held_shards / total_shards)`, so replicas do not each
  spend the whole budget.
- **Line pooling.** Each `from_number` is a line with `CAMPAIGN_LINE_CAPACITY` (default 5) concurrent calls. The
  least-loaded line is chosen per call. All lines full: the recipient goes back to `pending` for 5 s with **no attempt
  consumed** ("waiting for line"). A campaign with no `from_numbers` is not line-limited (Talko picks).
- **Circuit breaker** (per worker replica): 5 consecutive ambiguous trunk failures open it for 30 s; held recipients
  return to `pending` without consuming an attempt; after the cooldown one probe call decides (success closes,
  failure re-opens). Definite rejections count as the trunk being alive.
- `CAMPAIGN_DIAL_PROVIDER=fake` disables all caps (fake calls never produce outcomes, so caps would stall).

## Known limits (honest)
- Caps are **soft** across replicas: counts are read fresh each tick and shares are rounded up, so overshoot is at
  most about one call per replica per tick. A hard guarantee needs shared Redis counters (later, if measured).
- The breaker is per replica, not cluster-wide.
- Attempts held for a breaker or a line never consume `attempt_count`; a trunk outage therefore no longer burns retries
  for held recipients (this supersedes the Phase 3 note for the breaker path).
- Tenant-suspended auto-pause (E-22) is not in this phase.

## Tests
Water-fill math (share, bounds, rotation, zero/negative budget); line choice; breaker open/probe/close; in-flight cap
holds and resumes when outcomes arrive; partner budget shared fairly and small campaign not starved; partners
isolated; lines never above capacity and waiting recipients not burned; breaker holds dispatch without consuming
attempts then recovers; in-flight counting contract on memory and Mongo.

## Rollout
Dark behind `CAMPAIGNS_V2_TENANTS`. New indexes on `campaign_attempts` (campaign/partner/from_did + state), created at
first use. Rollback: redeploy previous build.
