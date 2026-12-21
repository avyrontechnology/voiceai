# Spec 0092: one Talko service credential, acting for the right partner

## Problem
Talko reached the engine with a single partner API key (`VOICEAI_API_KEY`) for two jobs: finding which agent owns a
dialled number, and getting the one-time ticket for a call's audio socket. Both are tenant-scoped to the key's owner,
so one key can only serve one partner. A key per partner in Talko's env does not scale.

## Behaviour
- New engine setting `TALKO_SERVICE_SECRET` (empty = the routes answer 404, as if absent). Talko presents it as
  `X-Talko-Service-Secret: <secret>` (not `Authorization`, which the identity middleware treats as a user key); compared in constant time. It is **not** a customer key and grants only the two
  actions below.
- `GET /api/v1/talko/service/resolve?number=&partner_id=` — finds the number across tenants. With `partner_id` it
  returns only a number whose recorded `talko_partner_id` matches (another partner's number is a 404). Without it, only
  an unambiguous single match is returned. Body is the existing resolve body (`agent_id`, `talko_partner_id`,
  `talko_vendor_config_id`). Unknown, unassigned, foreign and ambiguous are all the same 404.
- `POST /api/v1/talko/service/ws-ticket` `{partner_id}` — mints the usual 60 s single-use ws ticket for the tenant whose
  slug is that partner (`calls:write` only, role `member`, `auth_type="service"`). An unknown partner is a 404; no tenant
  is ever created here.
- Talko sends the partner it already knows from its own DID row; the engine never trusts it for more than "act as that
  tenant's calls socket", and the agent lookup behind the socket is still tenant-scoped.

## Not in this spec
Indexing a normalised digits column (the lookup scans the numbers collection, fine at today's size), rotating the secret
(set a new value on both sides), a per-call audit trail beyond the existing resolve log.

## Tests
Secret gate (missing/wrong/empty-disabled); resolve across tenants with and without partner; wrong partner and
ambiguity are 404; ticket for the partner's tenant only, unknown partner 404, ticket scope is calls only.
