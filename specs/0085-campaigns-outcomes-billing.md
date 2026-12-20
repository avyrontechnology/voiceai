# Spec 0085: campaigns outcomes + billing (Campaigns v2, Phase 2)

> Design source: `docs/plans/campaigns-v2-plan.md` sections 3.4, 8, 11. Builds on spec 0084 (merged) and
> console-core Phase 0 (`WalletChargeCall`, merged). Cross-repo: **talko** (proto + CDR + webhook payload) and **voiceai**.

## Goal

Every dialed attempt reaches a terminal state without manual action, and every connected call is charged exactly
once. Today the worker can only `accepted`/`unknown` an attempt and uses a `FakeTrunk`; this phase adds the real
carrier adapter, the outcome path and charging.

## Non-goals

Retry/backoff (0086), DNC/consent/timezone (0087), fair-share caps (0088), analytics/dispositions (0089), UI.
Talko behaviour for non-campaign callers stays byte-identical (all changes optional and additive).

## Interface contracts

### Talko (repo `talko`)
- `partner_telephony.proto`: `PlaceCallRequest.external_ref = 6` (`optional string`, <= 64 chars, `[A-Za-z0-9_-]`).
  Proto3 optional: old callers unaffected.
- `PartnerTelephonyServicer.PlaceCall`: validates `external_ref`, passes it in `context_data["external_ref"]`.
- `initiate_call`: persists `external_ref` on the CDR row (`cdr_dict["external_ref"]`), only when present.
- `TalkoCommonCDRHelper.create_filtered_cdr`: emits `"external_ref": cdr.get("external_ref")` so the existing signed
  `call.completed` webhook carries it. No new webhook mechanism; Obotaai is registered as an ordinary partner webhook
  config (URL = voiceai outcomes endpoint). Signature header already exists: `X-Talko-Signature: t=<ts>,v1=<hmac>`
  over `"<ts>.<raw body>"`, plus `X-Talko-Event-Id`.

### voiceai
- Vendored proto + `PartnerTelephonyClient.place_call(..., external_ref=...)` (regenerated stubs in `voiceai/pub`).
- `adapters/talko_dial.py`: `DialProvider` over the client; `DialAccepted(call_id)`; `UNAUTHENTICATED` -> `DialRejected("auth")`;
  transport/timeout -> raises (dialer records `unknown`, never retries). Selected by `CAMPAIGN_DIAL_PROVIDER=talko`.
- `POST /api/v1/campaigns/outcomes` (no session auth; HMAC): verifies `X-Talko-Signature` with the per-partner secret
  against any secret in `CAMPAIGN_OUTCOME_SECRETS` (constant-time, +-300 s timestamp window, 256 KiB body cap),
  resolves `external_ref` -> attempt, then applies the outcome. Idempotency is the attempt-state compare-and-set
  (a replay finds the attempt no longer `accepted|unknown` and answers `duplicate`); `X-Talko-Event-Id` is stored on
  the attempt for audit. No separate events collection. An outcome that beats the dialer's own `reserved -> accepted`
  write answers 503 so Talko redelivers.
  Unknown `external_ref` -> 200 + `ignored` (never an error that makes Talko retry forever); bad signature -> 401.
- Outcome mapping (plan section 11, validated by the pilot): `call_status=answered` and `talk_time>0` -> attempt
  `answered`, recipient `answered`, **charge**; `answered` with `talk_time==0` or `missed` -> attempt `missed`,
  recipient `failed` (Phase 3 turns this into retry); any other status -> attempt `failed`.
  All via CAS on the attempt state (`accepted|unknown -> answered|missed|failed`); replays are no-ops.
- `adapters/wallet_billing.py`: `BillingPort.charge_call(...)` over `WalletServiceClient.charge_call` (new RPC
  `WalletChargeCall`, idempotent on `call_id` server-side, console-core prices the call). `can_afford` is still an
  allow-all-by-default port; real balance guard is a follow-up.
- Reconciler `worker/reconciler.py`: attempts `accepted` older than N minutes (config) are resolved by asking Talko
  for the CDR by `call_id`; still unresolved after the max window -> `unknown`, surfaced, **never redialed**.
  The carrier lookup is the `OutcomeSource` port; **no Talko CDR-read adapter exists yet** (Talko exposes no gRPC for it),
  so until one is added unresolved attempts age into `unknown` and rely on webhook redelivery.
- Charge-retry: attempts with `answered` + `billing_state in (pending, failed)` are retried by the reconciler;
  `WalletChargeCall` is idempotent, so retries cannot double-charge.

## Data model

- `campaign_attempts` add: `partner_id`, `billing_state` (`not_applicable|pending|charged|failed`), `talk_seconds`,
  `charge_txn_id`, `outcome_at`, `outcome_event_id`.
- `Campaign` add `partner_id` (console partner id; set at creation from the caller's tenant mapping).
- Settings: `CAMPAIGN_OUTCOME_SECRETS` (comma-separated signing secrets; env only, never logged). Reconcile windows are
  constants (`RECONCILE_AFTER_MINUTES=15`, `GIVE_UP_AFTER_MINUTES=360`, `CHARGE_RETRY_SECONDS=60`).
- The charge idempotency key is the **attempt id** (not Talko's call id), so it can never collide with Talko's own debits.

## Security notes

- Outcomes endpoint authenticates only by HMAC; signature checked before any parse beyond the header, constant-time
  compare, timestamp window, body cap (256 KiB), no secret/phone in logs (ids only), uniform 401 for any signature
  failure (no oracle on partner existence).
- `external_ref` is an opaque attempt id (no PII) and is validated on both sides.
- Billing never trusts the webhook for money: the amount is computed by console-core from `talk_seconds`
  and the partner's configured rate; a missing rate means `billing_state=failed` + campaign flagged, not a free call.
- Talko API key per partner is read server-side from the existing secret store; never accepted from the API.

## Architecture delta

Adds voiceai -> talko (PlaceCall with external_ref), talko -> voiceai (signed webhook), voiceai -> console-core
(`WalletChargeCall`). Update `docs/architecture/campaigns.md`.

## Test plan

- Talko: servicer accepts/omits `external_ref`; CDR persists it; filtered payload carries it; old requests unchanged.
- voiceai: signature good/bad/stale/replayed-event; unknown ref ignored; every outcome mapping; CAS races between
  webhook and reconciler (exactly one wins); duplicate webhook -> one charge; charge failure then reconciler retry ->
  exactly one `WalletChargeCall` success; crash between `answered` and charge -> recovered; `FakeTrunk` + fake wallet
  chaos suite extending spec 0084's kill-at-every-step tests to the outcome path.
- Contract tests against the real console-core `WalletChargeCall` proto (golden request/response).

## Verification

`make check`, `make sec` in voiceai; `pytest` in talko; the extended `campaigns.bench` rung with outcomes enabled.

## Rollout

Dark behind `CAMPAIGNS_V2_TENANTS` (unchanged). Order: (1) talko deploy (additive), (2) register the Obotaai
webhook config per pilot partner, (3) set `CAMPAIGN_OUTCOME_SECRETS`, (4) switch `CAMPAIGN_DIAL_PROVIDER=talko`
for one pilot partner. Rollback: switch provider back to `fake`/scale worker to 0; additive schema only.
Nothing above ~10k recipients in production until Phases 2 and 4 are both live.
