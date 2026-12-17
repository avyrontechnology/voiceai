# Spec 0082: obotaai-gate-centralized-login

## Goal

When `TALKO_CENTRAL_LOGIN` is on, `AuthService.login` delegates credential
checking to console-core's `TalkoLogin` RPC but only ever consulted
`is_active` from the response. Console-core's own per-user "Is Obotaai
Enabled" admin toggle (User Configs page) and its per-partner equivalent were
never consulted here at all, so disabling either one only killed a user's
*current* console-core session — it never stopped them from logging into
Obotaai itself, the product this backend serves. This closes that gap: a
`false` on either flag now denies the Obotaai login outright, for both a
brand-new centrally-authenticated user and one already cached locally.

## Non-goals

- Not changing local (non-central-login) MongoDB auth — that path has no
  console-core identity to check against and is unaffected.
- Not adding a new flag/model of our own — console-core remains the sole
  owner of `is_obotaai_enabled`; this only reads what it already computes
  (same AND-of-user-and-partner-config semantics as its login JWT claim).
- Not retroactively revoking already-issued local JWTs/sessions minted
  before the flag flipped off — same caveat as console-core's own token fix:
  enforcement is at next login/refresh-via-central-login, not instantaneous
  session kill. (Session invalidation on toggle, if wanted, is a separate
  follow-up in console-core's `deactivate_user_sessions`, already in place
  for the console-core-side session only.)

## Interface contracts

- `console-core`: `TalkoLoginResponse` (proto) gains `bool is_obotaai_enabled
  = 9`. `AuthService.verify_talko_credentials` (service.py) now also fetches
  the caller's `UserConfig`/`PartnerConfig` rows and returns
  `is_obotaai_enabled` in its profile dict, computed identically to
  `get_token`'s existing `IS_OBOTAAI_ENABLED` token claim (user flag AND
  partner flag). `AuthServiceGRPC.TalkoLogin` (rpc.py) forwards it.
- `voiceai`: `TalkoAuthServiceClient.talko_login` (auth_service_client.py)
  surfaces the new field in its returned profile dict.
  `AuthService.login` (modules/auth/service.py) computes `is_disabled =
  not is_active or not is_obotaai_enabled` and persists it onto the local
  `User.disabled` field (both for a freshly-created user and an
  already-synced one), then raises `ForbiddenError("This account cannot
  access Obotaai")` before minting any session when `is_disabled` is true.
  A `ForbiddenError` is re-raised past the method's existing broad
  `except Exception` (gRPC-transport-failure fallback), so a real denial is
  never masked as "gRPC unavailable, fall back to local auth."

## Data model

No new collections/fields. `User.disabled` (existing field) gains a second
input (`is_obotaai_enabled`) alongside its existing one (`is_active`) when
synced from a centralized login. No migration/backfill: resolved fresh on
every central login, same as the rest of the synced profile.

## Security notes

- Fail-closed on the new flag by construction: `profile.get(key, True)`'s
  default only matters if console-core's response omits the key, which it
  no longer can once the proto field is populated server-side; this
  default choice mirrors the pre-existing `is_active` pattern for
  consistency, not a new risk (and never fires with console-core live).
- `ForbiddenError` (403) rather than `InvalidCredentialsError` (401): the
  credentials are genuinely valid (console-core confirmed them) and the
  distinction is intentional — this is "authenticated but not allowed,"
  not "wrong password," and the audit event (`login_failed`, detail
  `"obotaai access disabled"`) records which case it was.
- No new PII logging: the audit event logs the email (already logged on
  every other login/login_failed event in this method) and a static
  detail string, nothing from console-core's response body.

## Architecture delta

N/A — no new module boundary or trust perimeter; same TalkoLogin RPC call
site, one more field read from the same already-trusted response.

## Test plan

`voiceai/modules/auth/tests/test_login_console_delegation.py` (new, 5
cases): enabled flag logs in; per-user flag off denies even when partner
flag is on (and persists `disabled=True`); an already-synced user is
re-denied the moment the flag flips; `is_active=False` alone still denies;
a `ForbiddenError` never falls through to local-auth (would otherwise
surface as a misleading `InvalidCredentialsError`, since a central-login
user's local `password_hash` is empty).

Console-core side: `src/components/auth/tests/test_service.py` (2 new
cases on `verify_talko_credentials`) and `test_rpc.py` (1 updated + 1 new
case on `TalkoLogin`'s forwarding of the field).

## Verification

```sh
make test          # voiceai/modules + tests/arch (ruff/mypy unavailable in this env; see below)
poetry run pytest -q   # console-core, run from its own repo
```

`make lint` / `make lint-arch` / `make type` / `make sec` could not be run
in this environment (ruff and mypy are not installed in `.venv`) — flagged
to the repo owner rather than silently skipped; `make test` (pytest) is the
verification actually performed here.

## Rollout

Gated by the existing `TALKO_CENTRAL_LOGIN` env flag (unchanged) — this
only sharpens what already happens on that path, no new flag of its own.
Both repos (console-core's proto/response change and voiceai's consumption
of it) must deploy together: an old voiceai build against a new
console-core is harmless (the extra field is simply unused); a new voiceai
build against an old console-core would read `is_obotaai_enabled` as its
protobuf zero-value (`false`) and incorrectly deny every centralized login,
so voiceai's deploy must follow console-core's, not precede it.

## Burn-down

- [ ] None — this is additive enforcement on an existing, already-shipped
      delegation path; no shim to retire later.
