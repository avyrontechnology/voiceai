# 0099 — Call context bridge (attempt ref, call cap, carrier call id)

## Why
Talko forwarded the carrier's `start` event verbatim, so a phone-call session never learned which campaign attempt it served or the campaign's call cap. The per-campaign cap (spec 0097) and any attempt-to-transcript link had no data path.

## Behaviour
- Talko adds `start.customParameters` (Twilio Media Streams field) with at most `external_ref` and `max_call_duration_seconds`, as strings. Calls without context are unchanged.
- `TalkoInputHandler` validates and keeps only those two values (`external_ref` `[A-Za-z0-9_-]{1,64}`, cap 1–5 digits); everything else is dropped. A later duplicate start never erases earlier values.
- The hangup watchdog reads the cap from the handler (string digits) before the web init context (numbers) and the agent's `call_terminate`.
- The conversation report carries `external_ref`; `Execution` gains optional `external_ref` (≤64) and `call_sid` (≤128), saved at hangup and returned by the executions API. Empty for chat and non-campaign calls.

## Not in scope
Linking an attempt to its execution and the UI drawer (spec 0100).

## Tests
Parameter parser (valid, invalid, oversize, wrong type, extra keys), handler start, cap precedence and bad values, execution ids saved and sanitized.

## Rollout
Engine first or Talko first both safe: an old engine ignores `customParameters`; an old Talko sends none.
