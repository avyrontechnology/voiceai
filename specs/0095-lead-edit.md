# Spec 0095: add, edit and remove leads inside a lead list

## Problem
A lead list was write-once (CSV upload): fixing a name, adding a field such as `city`, or adding one more person meant
re-uploading the whole file.

## Behaviour (all `platform:write`, tenant-scoped like the rest of the module)
- `POST /lead-lists/{id}/leads` `{phone, name?, custom_fields?}` → the new lead (201). A phone already in the list is a
  409; fewer than 7 digits is a 400.
- `PATCH /lead-lists/{id}/leads/{lead_id}` `{phone?, name?, custom_fields?}`: only sent keys change; a sent
  `custom_fields` REPLACES the set, so adding a new field is sending the old set plus the new key, and removing one is
  leaving it out. Blank values are dropped like blank CSV cells. A phone that is another lead's is a 409.
- `DELETE /lead-lists/{id}/leads/{lead_id}`: soft delete.
- Add and delete keep the list's denormalised `lead_count` right. Limits: 30 fields, key <= 64, value <= 500, name <= 200.
- Campaigns already copied from the list keep their own copies; only future imports see the edit.

## Tests
Add/edit/delete round trips, duplicate phone on add and on edit (editing a lead to its own phone is fine), field
replace/add/remove, invalid phone and oversized fields, wrong list 404, count after add/delete, routes pinned.
