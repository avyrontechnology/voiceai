# 0102 — Outcome webhook: partner-bound secrets and setup (phase C)

## Why
Talko can push `call.completed` the moment a call ends, but nothing registered the webhook or gave the engine its secret, and one partner's secret could in principle settle another partner's attempt.

## Behaviour
- **Secret entries** in `CAMPAIGN_OUTCOME_SECRETS` are `secret` (legacy, accepted for any partner) or `partner_id:secret` (accepted only for that partner's attempts). Secrets are url-safe, so the last `:` splits them.
- The receiver finds which secret signed the event and holds the event to that partner. An attempt that belongs to another partner is ignored (logged, nothing changes, no charge).
- Unchanged: 256 KB cap, 300 s tolerance, uniform 401, duplicate and deferred (dial still in flight) handling.
- `scripts/register_outcome_webhook.sh <partner_id> [url]` (server, compose dir): Talko `ensure` (create, or repoint, reactivate and resubscribe), export the secret straight into `.env.voiceai` (never printed; the partner's entry is replaced, a backup is kept), recreate the engine. Safe to repeat.
- Talko (companion change): the Piopiy webhook handler now queues the partner `call.completed` when a delivery first makes the call final, through a publisher shared with the Tata Tele handler. A later leg (recording) sends nothing.

## Operational notes
- Without `partner_id:` entries the guard is off for that secret; use bound entries.
- Busy, failed and congestion are not pushed by Talko; the reconciler still handles them.
- Rotating a secret needs a Talko feature that does not exist yet.

## Tests
Entry parsing, signer matching, cross-partner ignore, unbound secret, receiver-level bound secret. Talko: Piopiy publish once, missed pushed, later leg silent, no partner, queue failure harmless, API-polled never publishes; provisioning create/repeat/repoint.
