# Spec 0087: campaigns compliance (Campaigns v2, Phase 4)

> Design source: `docs/plans/campaigns-v2-plan.md` E-8..E-11 and section 10. voiceai only (the spoken opt-out hook needs an engine change and is **not** in this phase).

## Goal
A number on the tenant's do-not-call list is never dialed, even if added mid-run; calls only happen inside the
recipient-local calling window; promotional campaigns only dial recipients with recorded consent. Rules are data.

## Interface
- **Policy pack** `policies/IN-2026-12.json` (pydantic-validated at load): `countries` (`["91"]`), `calling_window`
  `09:00-21:00`, `promotional_requires_consent`. A new rule = a new pack version, no logic deploy. Numbers whose
  country is not in the pack are `skipped(unsupported_country)`.
- **Dial-time gate** `CompliancePolicy.evaluate(campaign, recipient, now) -> Decision(allow|defer|dnc|skip)`,
  evaluated right before every trunk call (retries included). Order: country, DNC, consent, window.
  `defer` re-queues the recipient (`pending`, `queue_at` = next opening) so nothing is dropped and the campaign
  resumes by itself; `dnc` -> status `dnc`; `skip` -> `skipped`; both store `skip_reason`.
- **Timezones** (E-10): CSV `timezone` (invalid IANA name = per-row ingest error) > number-derived (single-zone
  countries exact) > multi-zone numbers need the window open in **every** candidate zone; unknown country never
  opens. Stored on the recipient with its source (`csv|number|ambiguous|unknown`). DST, half-hour zones and
  midnight-crossing windows are tested; `start == end` is closed.
- **Campaign fields**: `purpose` (`promotional|transactional|service`, default `service`), optional
  `window_start`/`window_end` (`HH:MM`, both or neither, start < end). A campaign window can **narrow, never widen**
  the pack window.
- **Consent**: CSV `consent_source` + `consent_at` (ISO; invalid = row error). Promotional rows lacking either are
  `skipped(consent)`.
- **DNC**: per tenant, unique (tenant, E.164 phone), collection `dnc_entries`. `POST /api/v1/campaigns/dnc`
  (add, <= 1000 numbers, any common format, normalized like ingest), `POST .../dnc/remove`, `GET .../dnc?after&limit`.
  `platform:write` / `platform:read`; flag-gated; never crosses tenants. A campaign with no tenant is skipped (fail closed).

## Fixed on the way
The worker's real-dialer wiring passed the billing adapter as the compliance policy (positional mix-up). Now explicit.

## Not in this phase (tracked)
Spoken "don't call me" hook (engine + talko), consent withdrawal read from the privacy module (E-11 live check),
erasure (E-12), A2P declared-number check, attempt-frequency rules ("max 2 per 24 h"), auto-pause on opt-out spikes,
DND-scrub attestation. Pack stays `IN-2026-12` defaults pending review against TRAI's consolidated text.

## Tests
Pack load; country-code prefixes; zone resolution order; IST half-hour edges; midnight crossing; multi-zone
intersection; DST; next-open; narrowing; evaluation order; consent matrix; CSV zone changing the verdict; CSV
meta/errors; DNC added mid-run never dialed; closed window defers without dropping then dials once; DNC store
contract (memory + Mongo); DNC API normalization, isolation, flag gate, limits; purpose/window validation.

## Rollout
Dark behind `CAMPAIGNS_V2_TENANTS`. Real-dial mode (`CAMPAIGN_DIAL_PROVIDER=talko`) uses the pack; `fake` mode allows
everything. Additive fields/collection; rollback = redeploy previous build.
