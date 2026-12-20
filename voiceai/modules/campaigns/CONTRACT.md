# campaigns CONTRACT

Owner: `squad-platform`. Design: spec 0084 (`specs/0084-campaigns-core.md`). Behind `CAMPAIGNS_V2_TENANTS`
(comma-separated tenant ids or `*`); a tenant not listed gets the same 404 as an unknown campaign.

## Routes (`platform:read` for GET, `platform:write` otherwise)

- `POST /api/v1/campaigns`, `GET /api/v1/campaigns`, `GET /api/v1/campaigns/{id}`
- `POST /api/v1/campaigns/{id}/recipients/uploads` -> `upload_id`
- `PUT  /api/v1/campaigns/{id}/recipients/uploads/{upload_id}?offset=N` raw CSV bytes; replaying an applied
  offset is a no-op, an offset gap is 409
- `POST /api/v1/campaigns/{id}/recipients/uploads/{upload_id}/complete`
- `GET  /api/v1/campaigns/{id}/recipients?status=&after=&limit=`
- `POST /api/v1/campaigns/{id}/{start|pause|resume|stop}` (illegal transition -> 409)

## Ports (core imports only these)

`DialProvider`, `CampaignStore`, `RecipientStore`, `AttemptStore`, `UploadStore`, `LeaseStore`, `BillingPort`
(stub), `CompliancePolicy` (stub), `Clock`, `IdGenerator`. Adapters live in `adapters/`.

## Guarantees

- A recipient is never dialed twice: attempt row written before the carrier call, every transition is a CAS,
  `unknown` and `awaiting_outcome` rows are never redialed.
- Tenant isolation: foreign campaign ids answer 404 on every route.

## Events

in: HTTP. out: none yet (outcomes arrive in Phase 2).
