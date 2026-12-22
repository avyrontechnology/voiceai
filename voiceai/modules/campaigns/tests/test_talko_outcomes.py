"""Pull path: Talko's GetCallByRef answers the reconciler without ever guessing."""

from __future__ import annotations

import grpc
import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.talko_outcomes import TalkoOutcomeSource
from voiceai.modules.campaigns.models import Attempt
from voiceai.modules.campaigns.tests.test_outcomes import dialed
from voiceai.modules.campaigns.tests.world import World

pytestmark = pytest.mark.asyncio


class _Client:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result, self.error, self.calls = result or {}, error, []

    async def get_call_by_ref(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def _attempt(partner: str = "p-1") -> Attempt:
    return Attempt(id="a1", attempt_id="a1", recipient_id="r1", campaign_id="c1", partner_id=partner)


def _rpc_error() -> grpc.aio.AioRpcError:
    return grpc.aio.AioRpcError(grpc.StatusCode.UNAVAILABLE, grpc.aio.Metadata(), grpc.aio.Metadata())


async def test_finished_answered_call_becomes_an_answered_report_with_the_recording():
    client = _Client(
        {
            "found": True,
            "finished": True,
            "call_status": "answered",
            "talk_time": 42,
            "call_recording": "https://r/x.mp3",
        }
    )
    report = await TalkoOutcomeSource(client).fetch(_attempt())
    assert report is not None and report.state == C.AttemptState.ANSWERED and report.talk_seconds == 42
    assert report.detail["recording_url"] == "https://r/x.mp3"
    assert client.calls[0]["partner_id"] == "p-1" and client.calls[0]["external_ref"] == "a1"


async def test_finished_missed_call_is_missed_and_zero_talk_answered_is_missed():
    missed = await TalkoOutcomeSource(_Client({"found": True, "finished": True, "call_status": "missed"})).fetch(
        _attempt()
    )
    zero = await TalkoOutcomeSource(
        _Client({"found": True, "finished": True, "call_status": "answered", "talk_time": 0})
    ).fetch(_attempt())
    assert missed.state == zero.state == C.AttemptState.MISSED  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "result", [{"found": False}, {"found": True, "finished": False, "call_status": "in-progress"}, {}]
)
async def test_unknown_or_unfinished_call_is_never_guessed(result):
    assert await TalkoOutcomeSource(_Client(result)).fetch(_attempt()) is None


@pytest.mark.parametrize("error", [_rpc_error(), TimeoutError()])
async def test_talko_trouble_means_try_again_later_not_failure(error):
    assert await TalkoOutcomeSource(_Client(error=error)).fetch(_attempt()) is None


async def test_attempt_without_partner_is_skipped_without_calling_talko():
    client = _Client({"found": True, "finished": True, "call_status": "answered", "talk_time": 9})
    assert await TalkoOutcomeSource(client).fetch(_attempt(partner="")) is None
    assert client.calls == []


async def test_reconciler_resolves_a_stale_attempt_through_the_real_source_and_charges_once():
    w = World(1)
    attempt, _, proc, wallet = await dialed(w)
    client = _Client({"found": True, "finished": True, "call_status": "answered", "talk_time": 30})
    w.clock.advance((C.RECONCILE_AFTER_MINUTES + 1) * 60)
    await proc.reconcile(TalkoOutcomeSource(client))
    await proc.reconcile(TalkoOutcomeSource(client))
    assert w.attempts.rows[attempt.attempt_id].state == C.AttemptState.ANSWERED
    assert wallet.calls == 1 and len(wallet.charges) == 1


def _stuck_attempt(w: World, minutes_ago: int):
    from datetime import timedelta

    a = _attempt()
    a.started_at = w.clock.now() - timedelta(minutes=minutes_ago)
    return a


@pytest.mark.parametrize("status", ["initiated", "in-progress", "connected", "not connected", "Ringing"])
async def test_a_call_stuck_before_its_final_state_fails_after_the_wait_and_not_before(status):
    w = World(0)
    client = _Client({"found": True, "finished": False, "call_status": status})
    source = TalkoOutcomeSource(client, clock=w.clock.now)
    assert await source.fetch(_stuck_attempt(w, C.STUCK_AFTER_MINUTES - 1)) is None
    report = await source.fetch(_stuck_attempt(w, C.STUCK_AFTER_MINUTES + 1))
    assert report is not None and report.state == C.AttemptState.FAILED and report.talk_seconds == 0


async def test_an_unfinished_call_with_an_unrecognized_status_is_never_failed():
    w = World(0)
    client = _Client({"found": True, "finished": False, "call_status": "something-new"})
    assert await TalkoOutcomeSource(client, clock=w.clock.now).fetch(_stuck_attempt(w, 600)) is None
