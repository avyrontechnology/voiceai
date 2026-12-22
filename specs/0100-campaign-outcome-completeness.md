# 0100 — Campaign outcome completeness (phase B)

## Why
Only answered/missed calls resolved cleanly. Busy/cancelled/failed spellings varied, stuck carrier records waited 6 h, a dial that timed out was never asked about, a recipient left `awaiting_outcome` forever after give-up, and a campaign could complete with calls still pending, losing the retries a late "missed" would queue.

## Behaviour
- **Status table** (`STATUS_OUTCOMES`): normalized carrier status (`No Answer`, `no-answer`, `noanswer`) -> missed; busy, cancelled -> missed; failed, congestion, channel unavailable, facility rejected and anything unknown -> failed. A new status is a new row.
- **Stuck calls**: Talko status `initiated`, `in_progress`, `connected`, `not_connected`, `ringing` still showing 30 min after the dial -> `failed` (reason `no_outcome`), never redialed. Unrecognised unfinished statuses are left alone.
- **Give-up deadline**: a recipient entering `awaiting_outcome` gets a 6 h deadline (`lease_until`). Past it the reaper ends it `failed` with `skip_reason=no_outcome`, never redialed.
- **Late correction**: a result arriving after give-up still resolves the attempt (`accepted`/`unknown`) and moves the recipient: answered -> `answered` (one charge); missed -> retry per policy; failed -> stays failed. `skip_reason` is cleared.
- **Timed-out dials** (`unknown` attempts) are asked about between 15 min and the 6 h deadline, then dropped from the work list (bounded scan).
- **Completion**: a campaign completes only when no recipient is pending, leased, dialing, waiting to retry or awaiting an outcome.
- **Call id**: the Talko call id from an outcome fills an empty attempt `call_id`; the dial-time id is never replaced.

## Operational notes
- Existing `awaiting_outcome` rows have no deadline and are not ended by the reaper; backfill `lease_until = started_at + 6 h` once if any exist.
- With the fake dial provider (no outcomes) campaigns now complete only after the 6 h deadline.

## Tests
Status table, stuck rule and its unrecognised-status guard, deadline, late answer/failure/miss, single charge, unknown-dial window, call id fill, bench and loop completion.
