"""Conversational tool-calling completion over LiteLLM (spec 0038, Phase D).

Streams real tokens plus any tool calls the model requests — the service
drives the tool-execution loop; this adapter only talks to the model one
call at a time. Imported at call time on purpose (the agents-adapter
precedent): `litellm` is heavy, and importing the chat package must stay
lightweight.

Deliberately NOT `voiceai.llms.litellm.LiteLLM.generate_stream`: that method
is voice's real-time audio-turn engine (TTS word-buffering, spoken pre-call
filler messages, CSV call tracing) — reusing it here would drag chat through
machinery built for a different medium. This adapter calls `litellm.acompletion`
directly and accumulates streamed tool-call deltas itself (the same
index-keyed accumulation `ToolCallAccumulator` uses, trimmed to what a text
turn needs: no filler message, no webhook dispatch).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Final

__all__ = ["CHAT_DEFAULT_MODEL", "stream_chat_turn"]

#: Fallback model when the agent row names none (operator-overridable).
CHAT_DEFAULT_MODEL: Final[str] = "gpt-4o-mini"

_EVENT_TOKEN: Final[str] = "token"
_EVENT_TOOL_CALLS: Final[str] = "tool_calls"


async def stream_chat_turn(
    messages: list[dict[str, Any]],  # why: the LLM wire seam is free-form message dicts
    tools: list[dict[str, Any]] | None = None,
    model: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Stream one chat turn through LiteLLM, tokens first, tool calls last.

    Args:
        messages: Full history (system first, alternating user/assistant/tool).
        tools: OpenAI function-calling schemas for this turn's attached tools,
            or `None`/empty to complete with no tools offered (an empty
            `tools` array is itself a 400 to most providers, so it is never
            sent — only omitted or populated).
        model: Provider model id, or `None` for the default.

    Yields:
        `{"type": "token", "text": ...}` per text delta, then at most one
        `{"type": "tool_calls", "calls": [{"id", "name", "arguments"}, ...]}`
        once the stream ends, if the model asked to call anything (arguments
        are already-parsed dicts — malformed JSON from the model resolves to
        an empty dict rather than failing the whole turn).
    """
    from litellm import acompletion  # call-time import — litellm is heavy (agents-adapter precedent)

    kwargs: dict[str, Any] = {"model": model or CHAT_DEFAULT_MODEL, "messages": messages, "stream": True}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"

    accumulated: dict[int, dict[str, Any]] = {}
    completion_stream = await acompletion(**kwargs)
    async for chunk in completion_stream:
        delta = chunk["choices"][0].get("delta", {})
        delta_tool_calls = getattr(delta, "tool_calls", None)
        if delta_tool_calls:
            for call in delta_tool_calls:
                index = call.index
                if index not in accumulated:
                    accumulated[index] = {
                        "id": call.id,
                        "name": call.function.name,
                        "arguments": call.function.arguments or "",
                    }
                else:
                    accumulated[index]["arguments"] += call.function.arguments or ""
            continue
        content = getattr(delta, "content", None)
        if content:
            yield {"type": _EVENT_TOKEN, "text": content}

    if accumulated:
        calls: list[dict[str, Any]] = []
        for entry in accumulated.values():
            try:
                parsed_arguments = json.loads(entry["arguments"]) if entry["arguments"] else {}
            except json.JSONDecodeError:
                parsed_arguments = {}
            calls.append({"id": entry["id"], "name": entry["name"], "arguments": parsed_arguments})
        yield {"type": _EVENT_TOOL_CALLS, "calls": calls}
