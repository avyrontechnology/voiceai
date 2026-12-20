"""Dispositions, the honest report and the per-recipient timeline."""

from __future__ import annotations

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import FakeWallet, MemoryDncStore, MemoryUploadStore
from voiceai.modules.campaigns.core.disposition import disposition
from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor, classify, outcome_detail
from voiceai.modules.campaigns.core.report import build_report, rate
from voiceai.modules.campaigns.errors import CampaignNotFoundError
from voiceai.modules.campaigns.ports import AttemptSummary
from voiceai.modules.campaigns.repository import CampaignsRepository
from voiceai.modules.campaigns.service import CampaignsService
from voiceai.modules.campaigns.tests.world import World

AS = C.AttemptState


@pytest.mark.parametrize(
    ("state", "talk", "status", "cause", "expected"),
    [
        (AS.ANSWERED, 45, "answered", "", "answered"),
        (AS.ANSWERED, 2, "answered", "", "answered_short"),
        (AS.MISSED, 0, "answered", "", "answered_short"),
        (AS.MISSED, 0, "busy", "", "busy"),
        (AS.MISSED, 0, "missed", "USER_BUSY", "no_answer"),
        (AS.MISSED, 0, "missed", "busy", "busy"),
        (AS.MISSED, 0, "no_answer", "", "no_answer"),
        (AS.FAILED, 0, "failed", "SUBSCRIBER_UNREACHABLE", "unreachable"),
        (AS.FAILED, 0, "failed", "invalid number", "rejected"),
        (AS.FAILED, 0, "failed", "", "failed"),
        (AS.UNKNOWN, 0, None, None, "unknown"),
        (AS.ACCEPTED, 0, None, None, "in_flight"),
    ],
)
def test_disposition_table(state, talk, status, cause, expected):
    assert disposition(state, talk, status, cause) == expected


def test_outcome_detail_is_bounded_and_recording_must_be_https():
    d = outcome_detail(
        {
            "call_status": "answered",
            "hangup_cause": "x" * 999,
            "hangup_by": "customer",
            "total_call_duration": 61.9,
            "call_recording": "https://rec.example/1.mp3",
        }
    )
    assert d["raw_status"] == "answered" and len(str(d["hangup_cause"])) == C.MAX_RAW_FIELD
    assert d["total_seconds"] == 61 and d["recording_url"] == "https://rec.example/1.mp3"
    assert "recording_url" not in outcome_detail({"call_recording": "http://insecure/1.mp3"})
    assert "recording_url" not in outcome_detail({"call_recording": "javascript:alert(1)"})
    assert outcome_detail({"total_call_duration": -5, "call_status": ""}) == {}


def test_rate_shows_its_working_and_never_invents_zero():
    assert rate(1, 4) == {"numerator": 1, "denominator": 4, "value": 0.25}
    assert rate(0, 0)["value"] is None


def test_report_totals_checks_and_unresolved():
    summary = AttemptSummary(
        total=6,
        by_state={"answered": 2, "missed": 2, "accepted": 1, "unknown": 1},
        by_disposition={"answered": 1, "answered_short": 1, "no_answer": 2, "in_flight": 1, "unknown": 1},
        by_billing={"charged": 2, "not_applicable": 4},
        talk_seconds=100,
    )
    r = build_report(
        "c1",
        {C.RecipientStatus.ANSWERED: 2, C.RecipientStatus.RETRY_WAIT: 0, C.RecipientStatus.PENDING: 3},
        summary,
        __import__("datetime").datetime(2026, 1, 1),
    )
    assert r["recipients"] == {"total": 5, "by_status": {"answered": 2, "pending": 3}}
    assert r["attempts"]["settled"] == 4 and r["attempts"]["unresolved"] == 2
    assert r["rates"]["answer_rate"] == {"numerator": 2, "denominator": 4, "value": 0.5}
    assert r["consistent"] and all(r["checks"].values())
    bad = build_report(
        "c1", {}, AttemptSummary(total=3, by_state={"answered": 1}), __import__("datetime").datetime(2026, 1, 1)
    )
    assert not bad["consistent"] and bad["rates"]["answer_rate"]["value"] is None


def service_for(w: World) -> CampaignsService:
    repo = CampaignsRepository(w.campaigns, w.recipients, w.attempts, MemoryUploadStore(), MemoryDncStore())
    return CampaignsService(repo, w.clock, w.ids, "t1", None)  # type: ignore[arg-type]


async def test_report_totals_equal_raw_attempt_counts_exactly_and_timeline_tells_the_story():
    w = World(recipients=6)
    await w.seed()
    claimer_rows = await w.recipients.claim_batch("c1", frozenset(range(4)), 6, w.clock.now(), "t", w.clock.now())
    d = w.dialer()
    for r in claimer_rows:
        await d.run_one(r, "t")
    proc = OutcomeProcessor(w.attempts, w.recipients, w.campaigns, FakeWallet(), w.clock)
    attempts = list(w.attempts.rows.values())
    outcomes = [
        classify("answered", 30, {"raw_status": "answered", "recording_url": "https://rec/1.mp3", "total_seconds": 35}),
        classify("answered", 2, {"raw_status": "answered"}),
        classify("busy", 0, {"raw_status": "busy"}),
        classify("missed", 0, {"raw_status": "missed"}),
        classify("failed", 0, {"hangup_cause": "unreachable"}),
    ]
    for a, report in zip(attempts, outcomes):
        assert await proc.apply(a.attempt_id, report, "e") == "applied"  # last attempt stays accepted (in flight)
    svc = service_for(w)
    rep = await svc.report("c1", "t1")
    raw = list(w.attempts.rows.values())
    assert rep["attempts"]["total"] == len(raw) == 6
    assert rep["attempts"]["by_state"] == {
        s: sum(1 for a in raw if a.state.value == s) for s in {a.state.value for a in raw}
    }
    assert sum(rep["attempts"]["by_disposition"].values()) == 6 and rep["consistent"]
    assert (
        rep["attempts"]["by_disposition"]["answered"] == 1 and rep["attempts"]["by_disposition"]["answered_short"] == 1
    )
    assert rep["attempts"]["unresolved"] == 1 and rep["talk_seconds"] == sum(a.talk_seconds for a in raw) == 32
    first = attempts[0]
    tl = await svc.timeline("c1", first.recipient_id, "t1")
    [a] = tl["attempts"]
    assert (
        a["disposition"] == "answered"
        and a["recording_url"] == "https://rec/1.mp3"
        and a["billing_state"] == "not_applicable"
        or a["billing_state"] in {"charged", "pending"}
    )
    assert a["talk_seconds"] == 30 and a["total_seconds"] == 35


async def test_timeline_and_report_refuse_foreign_tenants_and_foreign_recipients():
    w = World(recipients=2)
    await w.seed()
    svc = service_for(w)
    with pytest.raises(CampaignNotFoundError):
        await svc.report("c1", "t1x")
    other = w.campaigns.rows["c1"].model_copy(update={"campaign_id": "c2"})
    w.campaigns.rows["c2"] = other
    with pytest.raises(CampaignNotFoundError):
        await svc.timeline("c2", "r0", "t1")  # r0 belongs to c1
    with pytest.raises(CampaignNotFoundError):
        await svc.timeline("c1", "nope", "t1")


async def test_trunk_outcomes_get_dispositions_at_dial_time():
    w = World(recipients=3)
    await w.seed()
    w.trunk.reject = {"+919000000000"}
    w.trunk.explode = {"+919000000001"}
    d = w.dialer()
    rows = await w.recipients.claim_batch("c1", frozenset(range(4)), 3, w.clock.now(), "t", w.clock.now())
    for r in rows:
        await d.run_one(r, "t")
    kinds = {a.disposition for a in w.attempts.rows.values()}
    assert kinds == {"rejected", "unknown", None}
