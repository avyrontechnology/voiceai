# widget README

Per-agent embeddable chat (spec 0038 Phase E, Obotaai/Makunai Feature 4
parity). Two trust boundaries, two routers: `router` (admin issue/rotate/
revoke/status, scope-gated like every other module) and `public_router`
(`POST /chat/{agent_id}` under `WIDGET_PUBLIC_PATH_PREFIX`, mounted
separately by `app_factory.py` with its own non-credentialed CORS policy —
see `_ScopedCORSMiddleware` there).

The public route authenticates on a bare `X-Widget-Secret` header, never a
cookie or `Authorization`. It resolves `(agent_id, tenant_id)` from the
secret itself, binds that tenant, and then calls straight into
`voiceai.modules.chat.ChatService` — the exact same streaming pipeline the
authenticated console UI uses, re-exported from `chat`'s package `__all__`
for this reuse rather than duplicated here.

Deliberately out of scope for v1: a session-exchange/token-minting endpoint
(sending the secret directly per turn is simpler and avoids inventing an
unverified mechanism), and any session-listing route reachable with a
widget secret (a public, anonymous caller must never enumerate every
session an agent has held — see `CONTRACT.md`).
