# lead_lists CONTRACT

Owner: `squad-platform`.

## Routes

- `POST /api/v1/lead-lists/csv` — upload one CSV (`file`) + `field_mapping`
  (JSON column->target, multipart form) as a new lead list.
- `GET /api/v1/lead-lists` — list this tenant's lead lists.
- `GET /api/v1/lead-lists/{lead_list_id}` — resolve one list.
- `DELETE /api/v1/lead-lists/{lead_list_id}` — soft-delete a list and its leads.
- `GET /api/v1/lead-lists/{lead_list_id}/leads` — paginated leads of one list.

## Cross-module surface

- `LeadListsService.materialize_entries(lead_list_ids)` is the one method
  `voiceai.platform`'s batch-create hook calls (never the reverse — this
  module never imports `voiceai.platform`). Returns plain
  `{"to_number", "variables"}` dicts, deduped by phone across the given lists.

## Events

- in: CSV upload (multipart HTTP).
- out: none (synchronous CRUD).
