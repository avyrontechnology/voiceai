# lead_lists RUNBOOK

Owner: `squad-platform` (#squad-platform).

## Alerts

- 400 spike on `POST /lead-lists/csv`: malformed `field_mapping` JSON, a
  mapping with no column targeting `phone`, or an empty/oversized CSV
  (`MAX_CSV_ROWS`) — usually a UI/builder mismatch, not a service fault.
- 404 spike: unknown/foreign `lead_list_id` (confused-deputy guard).

## Scaling

Stateless service; one CSV upload inserts its list header plus one document
per deduped lead — bounded by `MAX_CSV_ROWS` per upload.

## Rollback

Revert the owning change; no migrations in normal operation (`lead_lists`
and `campaign_leads` are new collections with no prior schema).
