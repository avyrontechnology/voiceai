# chat CONTRACT

Owner: `squad-platform`.

## Routes

- `POST /api/v1/chat/{agent_id}` — SSE text turn (spec 0038).
- `GET /api/v1/chat/sessions?agent_id=` — bounded history list.

## Events

- in: chat turns (HTTP SSE).
- out: typed SSE frames (`event: token|tool_call|tool_result|error|done`, one JSON object per `data:` line) + terminal `data: [DONE]` (spec 0038 Phase D).
