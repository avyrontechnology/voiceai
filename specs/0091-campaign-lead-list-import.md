# Spec 0091: import saved lead lists into a campaign

## Goal
A campaign can take its recipients from saved lead lists (the lead_lists module Batches already use), not only from a
CSV upload. Same checks as a CSV row; nothing is dialled differently.

## Behaviour
- `POST /api/v1/campaigns/{id}/recipients/lead-lists` (`platform:write`), body
  `{lead_list_ids: [..1-20..], consent_source?: str, consent_at?: ISO datetime}` (consent fields come as a pair).
- The caller's own lists only: the lead_lists service is bound to the request tenant; an unknown or foreign list id is
  skipped, as in batch create. Leads are flattened and de-duplicated by phone across the lists.
- Each lead becomes a recipient exactly as a CSV row does: phone normalised to E.164 (a bad number is counted
  `invalid` with its row number), duplicates of an existing recipient are counted `duplicates`, the 50M cap applies.
- Variables = the lead's fields (name included). `timezone`, `consent_source`, `consent_at` found in a lead's fields
  are compliance columns, not variables, and win over the request-level consent; the request-level pair fills leads
  that have none. Promotional campaigns still skip recipients without consent (spec 0087): this adds no bypass.
- Response: `{accepted, duplicates, invalid, errors: [[row, reason], ..]}` (errors capped at `MAX_ERROR_ROWS`).
- Same flag gate and tenant isolation as every campaign route; a foreign campaign answers 404.

## Not in this spec
Live sync with a list after import (it is a one-time copy), per-list consent storage, unmapping a list.

## Tests
Import counts accepted/duplicate/invalid; second import of the same list is all duplicates; per-lead consent beats the
request pair; consent pair validation; foreign campaign 404; flag-off 404; read-only role refused.
