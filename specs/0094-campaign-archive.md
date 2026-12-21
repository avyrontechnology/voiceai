# Spec 0094: archive (make inactive) a campaign

## Problem
Finished and test campaigns pile up in the main list. Delete (0093) removes them; users also want a reversible way to
tuck them away.

## Behaviour
- `Campaign.archived: bool = False`, returned on every campaign payload. Nothing else about the campaign changes.
- `POST /campaigns/{id}/archive` and `POST /campaigns/{id}/unarchive` (`platform:write`): flip the flag, only for
  `draft`, `completed` or `stopped` campaigns (live ones are a 409). Idempotent: repeating either answers 200 with
  the current campaign. Each real change is written to the campaign event log (`archived` / `restored`).
- The list endpoint still returns every campaign; clients filter on `archived`.

## Tests
Archive/restore flips the flag and survives in the list payload, idempotent repeat, live campaign 409, event rows,
foreign tenant 404, routes pinned.
