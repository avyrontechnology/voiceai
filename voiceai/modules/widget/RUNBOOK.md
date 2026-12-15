# widget RUNBOOK

Owner: `squad-platform` (#squad-platform).

## Alerts

- 401 spike on the public chat route: either a wave of invalid/rotated-out
  secrets (check the `widget auth on rotated-out secret` warning rate first
  — a client still running an old snippet is the common case) or a genuine
  probing attempt (the 401 is deliberately opaque: identical whether the
  secret never existed, was revoked, or named an agent with no widget).
- 409/400 spike on `POST /widget/secrets/{agent_id}`: a caller issuing
  twice without reading the first response — rotate instead of issue.
- 404 spike on admin routes: unknown/foreign `agent_id` (confused-deputy
  guard, no-oracle 404 — same shape as chat's own agent resolution).

## Scaling

Stateless service; one row per agent in `agent_widget_secrets`. The public
route's per-request `chat_service`/tenant binding happens inside the route
body (not through FastAPI's automatic DI), so it carries the same
per-request construction cost as the authenticated chat path, plus one
secret-hash lookup.

## Rollback

Revert the owning change; no migrations in normal operation
(`agent_widget_secrets` is a new collection with no prior schema). Reverting
also removes `public_router`'s mount point and the
`_ScopedCORSMiddleware` path split in `app_factory.py` — check both before
assuming a partial revert is safe, since `_add_cors` would otherwise still
reference `WIDGET_PUBLIC_PATH_PREFIX` from a module no longer registered.
