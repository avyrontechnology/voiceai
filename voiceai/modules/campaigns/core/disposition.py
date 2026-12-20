"""Call disposition: a versioned pure function of the raw carrier fields (re-runnable over history).

Analytics only: it never changes billing (talk time decides that) or retries (the attempt state does).
"""

from __future__ import annotations

from voiceai.modules.campaigns import constants as C

SHORT_ANSWER_SECONDS = 3
UNREACHABLE_HINTS = ("unreachable", "switched", "not_reachable", "out_of_coverage")
REJECTED_HINTS = ("invalid", "unallocated", "rejected", "barred", "forbidden")


def disposition(state: C.AttemptState, talk_seconds: int, raw_status: str | None, hangup_cause: str | None) -> str:
    """One of: answered, answered_short, busy, no_answer, unreachable, rejected, failed, unknown, in_flight."""
    cause = (hangup_cause or "").lower()
    status = (raw_status or "").lower()
    if state == C.AttemptState.ANSWERED:
        return "answered" if talk_seconds >= SHORT_ANSWER_SECONDS else "answered_short"
    if state == C.AttemptState.MISSED:
        if status == "answered":  # connected but no talk time
            return "answered_short"
        return "busy" if "busy" in (status, cause) else "no_answer"
    if state == C.AttemptState.FAILED:
        if any(h in cause for h in UNREACHABLE_HINTS):
            return "unreachable"
        return "rejected" if any(h in cause for h in REJECTED_HINTS) else "failed"
    if state == C.AttemptState.UNKNOWN:
        return "unknown"
    return "in_flight"
