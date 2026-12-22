# 0105 — Schedule a campaign to start by itself

## Why
Customers want to load a list now and have the calls begin at a chosen time (for example 09:00 tomorrow) without anyone pressing Start.

## Behaviour
- `scheduled_at` (optional, must include a time zone offset; a bare time is a 422) is set when the campaign is created. It is not copied by "retry failed".
- New actions on `POST /campaigns/{id}/{action}`:
  - `schedule`: draft to scheduled. Needs recipients, a start time, and the start time in the future, else 400.
  - `unschedule`: scheduled back to draft. Nothing else changes.
  - Existing `start` (start now), `pause` and `stop` already work from scheduled.
- Each worker tick, before dialing, finds scheduled campaigns whose time has come and moves each with one compare-and-set, so replicas cannot both start it. Only status `scheduled` is ever promoted; draft, paused and stopped campaigns with a time never start by themselves.
- If the wallet cannot afford the campaign at that moment it is moved to `paused` and the event records `paused:no_funds_at_schedule`; it never dials into a block. Add funds, then resume.
- The daily limit, window and compliance rules apply as usual once it runs. A worker that was down at the start time starts it on its next tick (late, never skipped).

## Data
One optional field on the campaign row. No new collection, nothing rewritten.

## Tests
Zone required and returned; schedule validation (no time, past, no recipients); unschedule; start-now and stop from scheduled; not started early, started once due; two workers record one start; no funds pauses with reason; other statuses never auto-start; retry copy has no start time.
