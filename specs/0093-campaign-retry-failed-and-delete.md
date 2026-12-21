# Spec 0093: campaign "retry failed" and delete

## Problem
Batch Campaigns could re-run only its failed rows and be deleted; Campaigns (v2) could not, so old test rows pile up
and a few failures mean rebuilding a list by hand.

## Behaviour
- `POST /api/v1/campaigns/{id}/retry-failed` (`platform:write`): creates a NEW draft campaign named `<name> (retry)` with
  the source's settings and a copy of every `failed` and `exhausted` recipient (phone, variables, consent, explicit
  timezone) and returns it. Allowed once the source is `completed` or `stopped`; otherwise 409. No failed rows: 400.
  The source campaign and its history are never modified, so no state machine change and nothing is lost. DNC and
  consent are re-checked when the new campaign is started, as for any campaign.
- `DELETE /api/v1/campaigns/{id}` (`platform:write`): soft delete (`is_active=false`) only for `draft`, `completed`
  or `stopped`; a live campaign (`scheduled`, `running`, `paused`, `blocked_no_funds`) is a 409. Recipients, attempts
  and billing rows are kept for audit. A deleted campaign 404s and drops out of the list.

## Tests
Retry copies only failed+exhausted with their fields; refuses a running campaign and an all-answered one; delete
rules by status, 404 after delete, list excludes it, history kept; routes pinned.
