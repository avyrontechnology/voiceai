"""Outcome path: signature, classification, resolution races and exactly-once charging."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import FakeWallet
from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor, OutcomeSecret, classify, match_signature
from voiceai.modules.campaigns.ports import OutcomeReport
from voiceai.modules.campaigns.tests.world import World

SECRET = "s3cret"


def sign(body: bytes, ts: int, secret: str = SECRET) -> str:
    mac = hmac.new(secret.encode(), str(ts).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(secrets: list[str], header: str, body: bytes, now) -> bool:
    """True when any of these plain secrets signed the header (what the webhook checks, via `match_signature`)."""
    return match_signature([OutcomeSecret(s) for s in secrets], header, body, now) is not None


def test_signature_accepts_valid_and_any_configured_secret():
    w = World(0)
    now = w.clock.now()
    body = b'{"a":1}'
    assert verify_signature([SECRET], sign(body, int(now.timestamp())), body, now)
    assert verify_signature(["other", SECRET], sign(body, int(now.timestamp())), body, now)


@pytest.mark.parametrize("mutate", ["body", "secret", "stale", "future", "garbage", "empty", "no_v1"])
def test_signature_rejects(mutate):
    now = World(0).clock.now()
    ts, body = int(now.timestamp()), b'{"a":1}'
    header = {
        "body": sign(b'{"a":2}', ts),
        "secret": sign(body, ts, "wrong"),
        "stale": sign(body, ts - C.OUTCOME_TOLERANCE_SECONDS - 5),
        "future": sign(body, ts + C.OUTCOME_TOLERANCE_SECONDS + 5),
        "garbage": "nonsense",
        "empty": "",
        "no_v1": f"t={ts}",
    }[mutate]
    assert not verify_signature([SECRET], header, body, now)


def test_no_secrets_configured_rejects_everything():
    now = World(0).clock.now()
    assert not verify_signature([], sign(b"x", int(now.timestamp())), b"x", now)


@pytest.mark.parametrize(
    ("status", "talk", "state", "secs"),
    [
        ("answered", 42, C.AttemptState.ANSWERED, 42),
        ("answered", 0, C.AttemptState.MISSED, 0),
        ("answered", None, C.AttemptState.MISSED, 0),
        ("answered", -3, C.AttemptState.MISSED, 0),
        ("missed", 0, C.AttemptState.MISSED, 0),
        ("busy", 5, C.AttemptState.MISSED, 0),
        ("failed", 9, C.AttemptState.FAILED, 0),
        (None, 9, C.AttemptState.FAILED, 0),
    ],
)
def test_classify(status, talk, state, secs):
    assert classify(status, talk) == OutcomeReport(state, secs)


async def status_of(w: World, rid: str) -> C.RecipientStatus:
    row = await w.recipients.get(rid)
    assert row is not None
    return row.status


async def dialed(talko_world: World, wallet: FakeWallet | None = None):
    await talko_world.seed()
    d = talko_world.dialer()
    recipient = await talko_world.recipients.get("r0")
    campaign = await talko_world.campaigns.get("c1")
    rows = await talko_world.recipients.claim_batch(
        "c1",
        frozenset(range(4)),
        1,
        talko_world.clock.now(),
        "tok",
        talko_world.clock.now() + timedelta(minutes=5),
    )
    assert campaign is not None and recipient is not None
    await d.run_one(rows[0], "tok")
    attempt = next(iter(talko_world.attempts.rows.values()))
    wallet = wallet or FakeWallet()
    proc = OutcomeProcessor(
        talko_world.attempts, talko_world.recipients, talko_world.campaigns, wallet, talko_world.clock
    )
    return attempt, rows[0].recipient_id, proc, wallet


async def test_answered_charges_exactly_once_even_when_the_webhook_replays():
    w = World(3)
    attempt, rid, proc, wallet = await dialed(w)
    report = OutcomeReport(C.AttemptState.ANSWERED, 61)
    assert await proc.apply(attempt.attempt_id, report, "ev1") == "applied"
    assert await proc.apply(attempt.attempt_id, report, "ev1") == "duplicate"
    row = w.attempts.rows[attempt.attempt_id]
    assert row.state == C.AttemptState.ANSWERED and row.billing_state == C.BillingState.CHARGED
    assert row.charge_txn_id == f"txn-{attempt.attempt_id}" and row.talk_seconds == 61
    assert wallet.calls == 1 and (await status_of(w, rid)) == C.RecipientStatus.ANSWERED


async def test_missed_is_never_charged_and_goes_back_for_retry():
    w = World(3)
    attempt, rid, proc, wallet = await dialed(w)
    assert await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.MISSED), "e") == "applied"
    assert wallet.calls == 0
    assert w.attempts.rows[attempt.attempt_id].billing_state == C.BillingState.NOT_APPLICABLE
    assert (await status_of(w, rid)) == C.RecipientStatus.PENDING


async def test_unknown_reference_is_ignored():
    w = World(1)
    _, _, proc, wallet = await dialed(w)
    assert await proc.apply("nope", OutcomeReport(C.AttemptState.ANSWERED, 9), "e") == "ignored"
    assert wallet.calls == 0


async def test_outcome_arriving_before_the_dial_finished_is_deferred_then_applies():
    w = World(1)
    await w.seed()
    from voiceai.modules.campaigns.models import Attempt

    await w.attempts.insert(Attempt(attempt_id="a9", recipient_id="r0", campaign_id="c1", partner_id="p-1"))
    proc = OutcomeProcessor(w.attempts, w.recipients, w.campaigns, FakeWallet(), w.clock)
    report = OutcomeReport(C.AttemptState.ANSWERED, 10)
    assert await proc.apply("a9", report, "e") == "deferred"
    assert w.attempts.rows["a9"].state == C.AttemptState.RESERVED


async def test_unknown_attempt_is_resolved_by_a_late_outcome():
    w = World(1)
    w.trunk.explode.add("+919000000000")
    attempt, rid, proc, wallet = await dialed(w)
    assert w.attempts.rows[attempt.attempt_id].state == C.AttemptState.UNKNOWN
    assert await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.ANSWERED, 30), "e") == "applied"
    assert (await status_of(w, rid)) == C.RecipientStatus.ANSWERED and wallet.calls == 1


async def test_wallet_outage_leaves_charge_pending_and_the_reconciler_charges_once():
    w = World(1)
    wallet = FakeWallet()
    wallet.fail_next = 1
    attempt, _, proc, _ = await dialed(w, wallet)
    await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.ANSWERED, 20), "e")
    row = w.attempts.rows[attempt.attempt_id]
    assert row.billing_state == C.BillingState.PENDING and row.charge_txn_id is None
    await proc.reconcile(None)  # too soon to retry
    assert wallet.calls == 1
    w.clock.advance(C.CHARGE_RETRY_SECONDS + 1)
    await proc.reconcile(None)
    await proc.reconcile(None)
    assert row.billing_state == C.BillingState.CHARGED  # type: ignore[comparison-overlap]
    assert wallet.calls == 2 and len(wallet.charges) == 1


async def test_refused_charge_is_marked_failed_and_never_retried():
    w = World(1)
    wallet = FakeWallet()
    wallet.refuse.add("p-1")
    attempt, _, proc, _ = await dialed(w, wallet)
    await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.ANSWERED, 20), "e")
    assert w.attempts.rows[attempt.attempt_id].billing_state == C.BillingState.FAILED
    w.clock.advance(3600)
    await proc.reconcile(None)
    assert wallet.calls == 1


class _Source:
    def __init__(self, report: OutcomeReport | None) -> None:
        self.report = report

    async def fetch(self, attempt):
        return self.report


async def test_reconciler_resolves_stale_accepted_via_the_carrier_lookup():
    w = World(1)
    attempt, rid, proc, wallet = await dialed(w)
    w.clock.advance((C.RECONCILE_AFTER_MINUTES + 1) * 60)
    await proc.reconcile(_Source(OutcomeReport(C.AttemptState.ANSWERED, 15)))
    assert w.attempts.rows[attempt.attempt_id].state == C.AttemptState.ANSWERED and wallet.calls == 1


async def test_reconciler_gives_up_as_unknown_never_redials_and_fresh_attempts_are_left_alone():
    w = World(1)
    attempt, rid, proc, wallet = await dialed(w)
    await proc.reconcile(_Source(None))
    assert w.attempts.rows[attempt.attempt_id].state == C.AttemptState.ACCEPTED
    w.clock.advance((C.GIVE_UP_AFTER_MINUTES + 1) * 60)
    await proc.reconcile(_Source(None))
    assert w.attempts.rows[attempt.attempt_id].state == C.AttemptState.UNKNOWN
    assert len(w.trunk.calls) == 1 and wallet.calls == 0


async def test_webhook_json_round_trip_shape():
    body = json.dumps({"external_ref": "a1", "call_status": "answered", "talk_time": 12}).encode()
    parsed = json.loads(body)
    assert classify(parsed["call_status"], parsed["talk_time"]).state == C.AttemptState.ANSWERED


async def test_missed_call_is_retried_with_backoff_until_the_cap_then_exhausted():
    w = World(1)
    campaign = w.campaigns.rows["c1"]
    campaign.max_attempts, campaign.retry_delay_seconds = 2, 600
    attempt, rid, proc, wallet = await dialed(w)
    proc.unit = lambda: 0.5  # zero jitter
    assert await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.MISSED), "e1") == "applied"
    row = await w.recipients.get(rid)
    assert row is not None and row.status == C.RecipientStatus.PENDING and row.attempt_count == 1
    assert row.queue_at == w.clock.now() + timedelta(seconds=600)
    assert await w.recipients.claim_batch("c1", frozenset(range(4)), 5, w.clock.now(), "t", w.clock.now()) == []
    w.clock.advance(601)
    d = w.dialer()
    rows = await w.recipients.claim_batch("c1", frozenset(range(4)), 5, w.clock.now(), "t2", w.clock.now())
    await d.run_one(rows[0], "t2")
    second = [a for a in w.attempts.rows.values() if a.attempt_id != attempt.attempt_id][0]
    await proc.apply(second.attempt_id, OutcomeReport(C.AttemptState.MISSED), "e2")
    assert await status_of(w, rid) == C.RecipientStatus.EXHAUSTED
    assert wallet.calls == 0 and len(w.trunk.calls) == 2


async def test_answered_is_never_retried_and_failed_outcomes_are_final():
    w = World(2)
    attempt, rid, proc, _ = await dialed(w)
    await proc.apply(attempt.attempt_id, OutcomeReport(C.AttemptState.ANSWERED, 10), "e")
    assert await status_of(w, rid) == C.RecipientStatus.ANSWERED
    w2 = World(1)
    a2, r2, p2, _ = await dialed(w2)
    await p2.apply(a2.attempt_id, OutcomeReport(C.AttemptState.FAILED), "e")
    assert await status_of(w2, r2) == C.RecipientStatus.FAILED


def test_backoff_doubles_is_jittered_and_capped():
    from voiceai.modules.campaigns.core.retry import retry_delay
    from voiceai.modules.campaigns.models import Campaign

    c = Campaign(campaign_id="x", retry_delay_seconds=100, retry_max_delay_seconds=500)
    assert [retry_delay(c, n, 0.5).total_seconds() for n in (1, 2, 3, 4, 5)] == [100, 200, 400, 500, 500]
    assert retry_delay(c, 1, 0.0).total_seconds() == 80 and retry_delay(c, 1, 1.0).total_seconds() == 120
    assert retry_delay(c, 9, 1.0).total_seconds() == 500, "jitter never exceeds the cap"


async def test_retryable_trunk_rejection_is_retried_but_hard_rejection_is_not():
    w = World(2)
    await w.seed()
    w.trunk.reject_reason = "busy"
    w.trunk.reject = {"+919000000000"}
    d = w.dialer()
    d.unit = lambda: 0.5
    rows = await w.recipients.claim_batch("c1", frozenset(range(4)), 5, w.clock.now(), "t", w.clock.now())
    for r in rows:
        await d.run_one(r, "t")
    by = {r.phone_e164: r for r in w.recipients.rows.values()}
    assert by["+919000000000"].status == C.RecipientStatus.PENDING and by["+919000000000"].attempt_count == 1
    w.trunk.reject_reason = "invalid"
    w.clock.advance(C.DEFAULT_RETRY_DELAY_SECONDS + 1)
    rows = await w.recipients.claim_batch("c1", frozenset(range(4)), 5, w.clock.now(), "t3", w.clock.now())
    await d.run_one(rows[0], "t3")
    assert by["+919000000000"].status == C.RecipientStatus.FAILED  # type: ignore[comparison-overlap]
