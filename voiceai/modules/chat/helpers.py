"""Chat mapping helpers: sessions into wire shapes (AGENTS.md rule 1g).

Small formatting/mapping functions; the service orchestrates, these translate.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from voiceai.modules.chat import constants as C
from voiceai.modules.chat.models import ChatSession
from voiceai.modules.chat.schemas import ChatSessionView

__all__ = ["sse_reply_frames", "wire_chat_history", "wire_chat_session"]


def wire_chat_session(session: ChatSession) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one session for the history list endpoint.

    Args:
        session: The stored session.

    Returns:
        JSON-able `{session_id, agent_id, messages[]}` (audit fields stay server-side).
    """
    return ChatSessionView.model_validate(session).model_dump(mode="json")


def wire_chat_history(sessions: Sequence[ChatSession]) -> list[dict[str, Any]]:  # why: wire payloads are JSON-shaped
    """Shape every session for the history list endpoint.

    Args:
        sessions: The tenant-scoped rows for one agent, oldest first.

    Returns:
        One wire dict per session, in input order.
    """
    return [wire_chat_session(session) for session in sessions]


def _render_sse_frame(event: dict[str, Any]) -> str:
    """Render one typed SSE frame: `event:` line plus a one-line JSON `data:` body.

    Args:
        event: One event from `ChatService`'s reply stream — always carries
            `type`, which becomes the `event:` line verbatim.

    Returns:
        The frame, terminated by a blank line.
    """
    event_type = event["type"]
    body = {key: value for key, value in event.items() if key != "type"}
    return f"{C.SSE_EVENT_PREFIX} {event_type}\n{C.SSE_DATA_PREFIX} {json.dumps(body)}\n\n"


async def sse_reply_frames(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
    """Render a `ChatService` reply-event stream into SSE frames plus terminal `[DONE]`.

    Shared by `chat/controller.py` and `widget/controller.py` (spec 0038 Phase
    E): both post through `ChatService.post_message` and must render its
    event stream identically — a public embed and the console UI see the
    exact same frame shapes.

    Args:
        events: `ChatService.post_message`'s reply stream.

    Yields:
        One SSE frame per event, each terminated by a blank line.
    """
    async for event in events:
        yield _render_sse_frame(event)
    yield f"{C.SSE_DATA_PREFIX} {C.SSE_DONE_MARKER}\n\n"
