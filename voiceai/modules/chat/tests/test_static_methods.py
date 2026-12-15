"""Pure chat helpers: wire shaping and tool-ref extraction (spec 0038, Phase D)."""

from __future__ import annotations

from voiceai.modules.chat.models import ChatMessage, ChatToolCall
from voiceai.modules.chat.static_methods import extract_tool_refs, to_llm_messages

TOOL_ID = "http:get_weather"


def test_to_llm_messages_carries_tool_calls_on_the_assistant_turn() -> None:
    """An assistant turn with `tool_calls` carries the OpenAI tool-calls wire shape."""
    call = ChatToolCall(id="call_1", tool_id=TOOL_ID, arguments={"city": "nyc"})
    messages = [ChatMessage(role="assistant", content="", tool_calls=[call])]

    wire = to_llm_messages(messages, "sys")

    assistant = wire[1]
    assert assistant["role"] == "assistant"
    assert assistant["tool_calls"][0]["id"] == "call_1"
    assert assistant["tool_calls"][0]["function"]["name"] == TOOL_ID
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"city": "nyc"}'


def test_to_llm_messages_carries_tool_call_id_on_the_tool_turn() -> None:
    """A `tool` turn carries its `tool_call_id` so the model can correlate it."""
    messages = [ChatMessage(role="tool", content="72F", tool_call_id="call_1")]

    wire = to_llm_messages(messages, "sys")

    assert wire[1] == {"role": "tool", "content": "72F", "tool_call_id": "call_1"}


def test_extract_tool_refs_prefers_top_level() -> None:
    """A top-level `tool_refs` wins over any task-nested refs."""
    config = {"tool_refs": [TOOL_ID], "tasks": [{"tools_config": {"api_tools": {"tool_refs": ["other:tool"]}}}]}

    assert extract_tool_refs(config) == [TOOL_ID]


def test_extract_tool_refs_falls_back_to_the_first_task() -> None:
    """With no top-level refs, the first task's `tools_config.api_tools.tool_refs` wins."""
    config = {"tasks": [{"tools_config": {"api_tools": {"tool_refs": [TOOL_ID]}}}]}

    assert extract_tool_refs(config) == [TOOL_ID]


def test_extract_tool_refs_is_empty_when_none_are_attached() -> None:
    """An agent with no tool refs anywhere answers an empty list, never an error."""
    assert extract_tool_refs({"tasks": []}) == []
