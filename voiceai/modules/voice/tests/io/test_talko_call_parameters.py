"""The relay's start-event parameters: validated, whitelisted, and never fatal."""

from __future__ import annotations

import asyncio

import pytest

from voiceai.modules.voice.io.input.telephony_providers.talko import TalkoInputHandler, parse_call_parameters

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            {"external_ref": "att_01-AB", "max_call_duration_seconds": "90"},
            {"external_ref": "att_01-AB", "max_call_duration_seconds": "90"},
        ),
        ({"external_ref": "att-1"}, {"external_ref": "att-1"}),
        ({"max_call_duration_seconds": "120"}, {"max_call_duration_seconds": "120"}),
        ({"external_ref": "bad ref!", "max_call_duration_seconds": "9x"}, {}),
        ({"external_ref": "a" * 65, "max_call_duration_seconds": "123456"}, {}),
        ({"external_ref": 5, "max_call_duration_seconds": 90}, {}),
        ({"external_ref": "ok", "voiceai_agent_id": "x", "anything": "else"}, {"external_ref": "ok"}),
        (None, {}),
        ("text", {}),
        ([], {}),
    ],
)
async def test_only_valid_whitelisted_values_survive(raw, expected):
    assert parse_call_parameters(raw) == expected


def _handler() -> TalkoInputHandler:
    h = TalkoInputHandler.__new__(TalkoInputHandler)
    h.stream_sid_ready = asyncio.Event()
    h.call_sid = h.stream_sid = None
    h.call_parameters = {}
    return h


async def test_call_start_reads_parameters_next_to_the_ids():
    h = _handler()
    await h.call_start(
        {
            "start": {
                "callSid": "cs-1",
                "streamSid": "ss-1",
                "customParameters": {"external_ref": "att-9", "max_call_duration_seconds": "60"},
            }
        }
    )
    assert (h.call_sid, h.stream_sid) == ("cs-1", "ss-1")
    assert h.call_parameters == {"external_ref": "att-9", "max_call_duration_seconds": "60"}


async def test_call_start_without_parameters_leaves_calls_unchanged_and_keeps_earlier_values():
    h = _handler()
    await h.call_start({"start": {"callSid": "cs-1", "streamSid": "ss-1"}})
    assert h.call_parameters == {}
    h.call_parameters = {"external_ref": "keep"}
    await h.call_start({"start": {"callSid": "cs-1", "streamSid": "ss-1"}})  # a duplicate start must not erase them
    assert h.call_parameters == {"external_ref": "keep"}
