"""Persisted chat sessions: one bounded turn history per agent conversation (spec 0038).

Tenant-stamped rows in the `chat_sessions` collection; `id` is pinned to the
`session_id` natural key (`ses_` prefix). Messages are capped at 100 on write
(oldest drop) so a long-lived session cannot grow without bound (AGENTS.md §5).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from voiceai.common.datetime_utils import utc_now
from voiceai.database.base import BaseFields
from voiceai.modules.chat.constants import ChatRole as ChatRole

__all__ = ["ChatMessage", "ChatRole", "ChatSession", "ChatToolCall"]


class ChatToolCall(BaseModel):
    """One tool invocation the model requested (OpenAI tool-call shape, trimmed).

    Attributes:
        id: The model-minted call id — a `tool`-role reply message echoes it
            back as `tool_call_id` (OpenAI's own correlation contract).
        tool_id: Canonical executed id (what the LLM saw as the function name).
        arguments: Parsed call arguments (never the raw, possibly-truncated
            JSON string a streamed call accumulates).
    """

    id: str = Field(..., min_length=1)
    tool_id: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)  # why: call arguments are free-form JSON


class ChatMessage(BaseModel):
    """One stored turn in a chat session.

    Attributes:
        role: Who spoke (`user`, `assistant`, or `tool`).
        content: The turn text. Blank for an `assistant` turn that only
            carries `tool_calls` (OpenAI sends no text there), or for a
            `tool` turn whose result is empty.
        tool_calls: Set on an `assistant` turn that called tools instead of
            (or alongside) replying with text.
        tool_call_id: Set on a `tool` turn — the id of the call it answers.
        ts: When the turn was appended, timezone-aware UTC.
    """

    role: ChatRole
    content: str = ""
    tool_calls: list[ChatToolCall] | None = None
    tool_call_id: str | None = None
    ts: datetime = Field(default_factory=utc_now)


class ChatSession(BaseFields):
    """One text conversation with an agent: the bounded turn history (spec 0038).

    Attributes:
        session_id: Natural key, also pinned as `id` by the repository.
        agent_id: The agent this history belongs to (confused-deputy guard:
            a post must address the same agent or it answers 404).
        messages: Oldest-first turns, capped at `MAX_HISTORY` on write.
    """

    session_id: str = Field(..., min_length=1)
    agent_id: str = Field(..., min_length=1)
    messages: list[ChatMessage] = Field(default_factory=list)
