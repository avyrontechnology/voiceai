# widget CONTRACT

Owner: `squad-platform`.

## Routes

Admin (credentialed, `platform:read`/`platform:write`, tenant-scoped):

- `POST /api/v1/widget/secrets/{agent_id}` — issue a new embed secret.
  400 if one already exists for this agent — rotate it instead.
- `POST /api/v1/widget/secrets/{agent_id}/rotate` — rotate it; the prior
  digest keeps working for one grace window (logged on use).
- `DELETE /api/v1/widget/secrets/{agent_id}` — revoke: both digests stop
  working immediately (fail closed — `find_by_secret_hash` only matches
  active documents).
- `GET /api/v1/widget/secrets/{agent_id}` — status only; never returns the
  plaintext (issue/rotate are the only routes that ever do, exactly once).

Public (no cookie, no `Authorization`, no console principal):

- `POST /api/v1/public/widget/chat/{agent_id}` — one chat turn, authenticated
  by the `X-Widget-Secret` header alone. The path's `agent_id` must match the
  secret's own agent (confused-deputy guard: a secret minted for agent A is
  never usable to chat with agent B through this parameter). Streams the
  same typed SSE contract as `voiceai.modules.chat`
  (`CONTRACT.md` there) via the shared `sse_reply_frames` renderer.

Deliberately absent: a public, widget-secret-authenticated equivalent of
`GET /chat/sessions`. Session continuation for one visitor works through the
existing `session_id` round-trip (the client echoes back the id from a
prior turn) — never through a listing endpoint, which would let any
anonymous widget caller enumerate every other visitor's conversation with
that agent.

**Session hardening (post-launch pass):** every visitor of one embed shares
the same widget secret, so once the secret and `agent_id` check narrow a
caller to the right tenant+agent, `session_id` alone is what stops one
visitor from resuming another visitor's session — it is a bearer credential
here, not just a lookup key. `ChatService` mints it via
`voiceai.common.ids.new_secure_id` (128-bit CSPRNG), not the general-purpose
`new_id` (48-bit) every other module's ids use — see that function's
docstring and `chat/service.py::_load_or_create_session`.

## Cross-module surface

- Imports `PostChatBody`, `SSE_MEDIA_TYPE`, `SESSION_ID_HEADER`, and
  `sse_reply_frames` from `voiceai.modules.chat`'s package `__all__` (not
  from `chat`'s submodules directly — AGENTS.md §3.1 sibling-use rule) to
  render the public route's response identically to chat's own.
- Calls `voiceai.modules.chat.ChatService.post_message` directly, after
  manually `bind_tenant`-ing the secret's resolved tenant (the public route
  has no ambient tenant until the secret is checked — the per-request
  `chat_service` provider must not be constructed before that point, or it
  pins to the wrong tenant; see `voiceai.core.container._build_chat_service`).

## Events

- in: HTTP (admin CRUD + the public chat POST).
- out: none (synchronous; the public route's response is the SSE stream
  itself, not a side-effecting event).
