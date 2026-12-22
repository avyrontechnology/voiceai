"""Pure core: transitions, shard math, ETA, ingest."""

from __future__ import annotations

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.ingest import normalize_phone, parse_chunk, sanitize_variable
from voiceai.modules.campaigns.core.scheduler import estimate_eta, shard_for
from voiceai.modules.campaigns.core.states import (
    CAMPAIGN_TRANSITIONS,
    RECIPIENT_TRANSITIONS,
    TERMINAL_RECIPIENT,
)

CS, RS = C.CampaignStatus, C.RecipientStatus


def can_transition_campaign(current: C.CampaignStatus, target: C.CampaignStatus) -> bool:
    return target in CAMPAIGN_TRANSITIONS[current]


def can_transition_recipient(current: C.RecipientStatus, target: C.RecipientStatus) -> bool:
    return target in RECIPIENT_TRANSITIONS[current]


def test_campaign_transitions():
    assert can_transition_campaign(CS.RUNNING, CS.PAUSED) and can_transition_campaign(CS.PAUSED, CS.RUNNING)
    assert can_transition_campaign(CS.RUNNING, CS.BLOCKED_NO_FUNDS) and can_transition_campaign(
        CS.BLOCKED_NO_FUNDS, CS.RUNNING
    )
    for end in (CS.COMPLETED, CS.STOPPED):
        assert not any(can_transition_campaign(end, t) for t in CS)
    assert not can_transition_campaign(CS.DRAFT, CS.PAUSED)


def test_recipient_transitions():
    assert can_transition_recipient(RS.PENDING, RS.LEASED) and not can_transition_recipient(RS.PENDING, RS.DIALING)
    assert not can_transition_recipient(RS.DIALING, RS.PENDING), "a dialing row must never go back to pending"
    assert not can_transition_recipient(RS.AWAITING_OUTCOME, RS.PENDING)
    assert {RS.ANSWERED, RS.FAILED, RS.DNC, RS.EXHAUSTED, RS.SKIPPED} == TERMINAL_RECIPIENT


def test_shard_stable_and_in_range():
    assert shard_for("abc", 64) == shard_for("abc", 64)
    assert all(0 <= shard_for(f"r{i}", 7) < 7 for i in range(500))
    assert len({shard_for(f"r{i}", 8) for i in range(500)}) == 8
    with pytest.raises(ValueError):
        shard_for("x", 0)


def test_eta():
    eta = estimate_eta(10_000_000, 500, 40, 12)
    assert round(eta["dial_hours"]) == 222 and eta["calendar_days"] == 19
    assert estimate_eta(0, 1, 1)["calendar_days"] == 0
    for bad in ((1, 0, 40), (1, 1, 0), (1, 1, 40, 0), (1, 1, 40, 25)):
        with pytest.raises(ValueError):
            estimate_eta(*bad)


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("9876543210", "+919876543210"),
        ("+91 98765-43210", "+919876543210"),
        ("0091 9876543210", "+919876543210"),
        ("+14155550123", "+14155550123"),
        ("(415) 555-0123", None),
        ("", None),
        ("12345", None),
        ("+0123456789", None),
        ("+1234567890123456", None),
        ("abc", None),
        ("5876543210", None),
    ],
)
def test_normalize_phone(raw, want):
    assert normalize_phone(raw) == want


def test_sanitize_variable():
    assert sanitize_variable('=HYPERLINK("x")') == 'HYPERLINK("x")'
    assert sanitize_variable("  +cmd|' /C calc'!A0") == "cmd|' /C calc'!A0"
    assert len(sanitize_variable("a" * 5000)) == C.MAX_VARIABLE_LENGTH


def test_parse_chunk_resumes_across_chunk_boundaries():
    data = "phone,name\n9876543210,Asha\nbad,Raj\n9123456780,=Evil\n"
    whole = parse_chunk(data, None, 0, final=True)
    carry, header, line, rows, errors = "", None, 0, [], []
    for i in range(0, len(data), 7):  # arbitrary tiny chunks, including mid-line splits
        part = parse_chunk(carry + data[i : i + 7], header, line, final=False)
        carry, header, line = part.carry, part.header, part.next_line
        rows += part.rows
        errors += part.errors
    last = parse_chunk(carry, header, line, final=True)
    rows += last.rows
    errors += last.errors
    assert rows == whole.rows == [("+919876543210", {"name": "Asha"}, {}), ("+919123456780", {"name": "Evil"}, {})]
    assert errors == whole.errors == [(3, "invalid phone")]


def test_parse_chunk_missing_phone_column_and_blank_lines():
    out = parse_chunk("name,city\nA,B\n", None, 0, final=True)
    assert out.errors[0] == (1, "missing phone column")
    ok = parse_chunk("PHONE\n\n9876543210\n", None, 0, final=True)
    assert ok.rows == [("+919876543210", {}, {})]
