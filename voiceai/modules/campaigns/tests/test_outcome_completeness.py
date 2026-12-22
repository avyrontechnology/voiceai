"""Phase B: status table, give-up end state, late correction, completion, call id."""

from __future__ import annotations

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.outcomes import classify, normalize_status, outcome_detail
from voiceai.modules.campaigns.ports import OutcomeReport
from voiceai.modules.campaigns.tests.test_outcomes import dialed
from voiceai.modules.campaigns.tests.world import World
from voiceai.modules.campaigns.worker.reaper import reap

pytestmark = pytest.mark.asyncio

RS, AS = C.RecipientStatus, C.AttemptState


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("Busy", AS.MISSED),
        ("No Answer", AS.MISSED),
        ("no-answer", AS.MISSED),
        ("NOANSWER", AS.MISSED),
        ("Cancelled", AS.MISSED),
        ("canceled", AS.MISSED),
        ("missed", AS.MISSED),
        ("Congestion", AS.FAILED),
        ("Channel Unavailable", AS.FAILED),
        ("Facility rejected", AS.FAILED),
        ("failed", AS.FAILED),
        ("something-new", AS.FAILED),
        (None, AS.FAILED),
        ("", AS.FAILED),
    ],
)
async def test_status_table_maps_every_known_carrier_status(raw, state):
    assert classify(raw, 0).state == state


async def test_answered_needs_talk_time_in_any_spelling():
    assert classify("Answered", 12).state == AS.ANSWERED
    assert classify("answered", 0).state == AS.MISSED
    assert normalize_status(" No Answer ") == "no_answer" and normalize_status("in-progress") == "in_progress"


async def test_outcome_detail_keeps_a_bounded_call_id_only():
    assert outcome_detail({"call_id": "k-1"})["call_id"] == "k-1"
    assert "call_id" not in outcome_detail({"call_id": "x" * 200})
    assert "call_id" not in outcome_detail({"call_id": 5})


async def test_outcome_fills_a_missing_call_id_but_never_replaces_the_dial_time_one():
    w = World(2)
    attempt, _, proc, _ = await dialed(w)
    w.attempts.rows[attempt.attempt_id].call_id = None
    await proc.apply(attempt.attempt_id, OutcomeReport(AS.MISSED, 0, {"call_id": "carrier-9"}), "e1")
    assert w.attempts.rows[attempt.attempt_id].call_id == "carrier-9"
    other, _, proc2, _ = await dialed(World(1))
    kept = other.call_id
    await proc2.apply(other.attempt_id, OutcomeReport(AS.MISSED, 0, {"call_id": "different"}), "e2")
    assert kept is not None and kept != "different"


async def test_silent_call_ends_failed_with_no_outcome_after_the_deadline_and_never_redials():
    w = World(1)
    attempt, rid, _, _ = await dialed(w)
    row = await w.recipients.get(rid)
    assert row.status == RS.AWAITING_OUTCOME and row.lease_until is not None
    await reap(w.recipients, w.attempts, w.clock)
    assert (await w.recipients.get(rid)).status == RS.AWAITING_OUTCOME  # not yet
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    assert (await reap(w.recipients, w.attempts, w.clock))["gave_up"] == 1
    done = await w.recipients.get(rid)
    assert (done.status, done.skip_reason) == (RS.FAILED, C.NO_OUTCOME_REASON)
    assert len(w.trunk.calls) == 1


async def test_a_late_answer_corrects_a_given_up_recipient_and_charges_once():
    w = World(1)
    attempt, rid, proc, wallet = await dialed(w)
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    await reap(w.recipients, w.attempts, w.clock)
    await proc.reconcile(None)  # accepted -> unknown at the same deadline
    assert w.attempts.rows[attempt.attempt_id].state == AS.UNKNOWN
    assert await proc.apply(attempt.attempt_id, OutcomeReport(AS.ANSWERED, 20), "late") == "applied"
    fixed = await w.recipients.get(rid)
    assert (fixed.status, fixed.skip_reason) == (RS.ANSWERED, None)
    assert await proc.apply(attempt.attempt_id, OutcomeReport(AS.ANSWERED, 20), "late") == "duplicate"
    assert wallet.calls == 1 and len(wallet.charges) == 1


async def test_a_late_failure_leaves_a_given_up_recipient_failed():
    w = World(1)
    attempt, rid, proc, _ = await dialed(w)
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    await reap(w.recipients, w.attempts, w.clock)
    await proc.reconcile(None)
    await proc.apply(attempt.attempt_id, OutcomeReport(AS.FAILED, 0), "late")
    assert (await w.recipients.get(rid)).status == RS.FAILED


async def test_a_late_miss_requeues_a_given_up_recipient_for_a_retry_and_clears_the_reason():
    w = World(1)
    attempt, rid, proc, _ = await dialed(w)
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    await reap(w.recipients, w.attempts, w.clock)
    await proc.reconcile(None)
    await proc.apply(attempt.attempt_id, OutcomeReport(AS.MISSED, 0), "late")
    back = await w.recipients.get(rid)
    assert back.status in (RS.PENDING, RS.EXHAUSTED) and back.skip_reason is None


async def test_timed_out_dial_is_asked_about_until_the_deadline_then_dropped():
    w = World(1)
    attempt, rid, proc, _ = await dialed(w)
    w.attempts.rows[attempt.attempt_id].state = AS.UNKNOWN  # a dial that timed out
    asked = []

    class _Src:
        async def fetch(self, a):
            asked.append(a.attempt_id)
            return None

    w.clock.advance((C.RECONCILE_AFTER_MINUTES + 1) * 60)
    await proc.reconcile(_Src())
    assert asked == [attempt.attempt_id]
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    asked.clear()
    await proc.reconcile(_Src())
    assert asked == []  # past the deadline it is no longer chased


async def test_reconcile_handles_naive_datetimes_as_mongo_returns_them():
    w = World(1)
    attempt, rid, proc, _ = await dialed(w)
    row = w.attempts.rows[attempt.attempt_id]
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    row.started_at = row.started_at.replace(tzinfo=None)
    await proc.reconcile(None)
    assert w.attempts.rows[attempt.attempt_id].state == AS.UNKNOWN


# ---- partner-bound webhook secrets (spec 0102) ----
from voiceai.modules.campaigns.core.outcomes import OutcomeSecret, match_signature, parse_outcome_secrets  # noqa: E402
from voiceai.modules.campaigns.tests.test_outcomes import sign  # noqa: E402


def test_secret_entries_parse_with_and_without_a_partner():
    got = parse_outcome_secrets(["plain-secret", "acme:abc_DEF-123", " ", "a:b:sec"])
    assert got == (OutcomeSecret("plain-secret"), OutcomeSecret("abc_DEF-123", "acme"), OutcomeSecret("sec", "a:b"))


def test_match_returns_the_signing_secret_and_nothing_for_a_stranger():
    from datetime import datetime, timezone

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    secrets = parse_outcome_secrets(["acme:s-one", "globex:s-two"])
    header = sign(b"{}", int(now.timestamp()), "s-two")
    assert match_signature(secrets, header, b"{}", now) == OutcomeSecret("s-two", "globex")
    assert match_signature(secrets, sign(b"{}", int(now.timestamp()), "nope"), b"{}", now) is None


async def test_a_partners_secret_cannot_settle_another_partners_attempt():
    w = World(1)
    attempt, rid, proc, wallet = await dialed(w)
    owner = w.attempts.rows[attempt.attempt_id].partner_id
    report = OutcomeReport(AS.ANSWERED, 20)
    assert await proc.apply(attempt.attempt_id, report, "e1", partner_id=owner + "-other") == "ignored"
    assert w.attempts.rows[attempt.attempt_id].state == AS.ACCEPTED and not wallet.charges
    assert await proc.apply(attempt.attempt_id, report, "e2", partner_id=owner) == "applied"
    assert len(wallet.charges) == 1


async def test_unbound_secret_still_applies_for_any_partner():
    w = World(1)
    attempt, _, proc, _ = await dialed(w)
    assert await proc.apply(attempt.attempt_id, OutcomeReport(AS.MISSED, 0), "e1", partner_id=None) == "applied"
