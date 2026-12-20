"""Report assembly: pure arithmetic over stored aggregates; rates carry numerator and denominator."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.ports import AttemptSummary

SETTLED = ("answered", "answered_short", "busy", "no_answer", "unreachable", "rejected", "failed")


def rate(numerator: int, denominator: int) -> dict[str, Any]:  # why: JSON-shaped
    """A rate that shows its working; None when there is nothing to divide by (never a made-up 0%)."""
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": round(numerator / denominator, 4) if denominator else None,
    }


def build_report(
    campaign_id: str, recipients: dict[C.RecipientStatus, int], attempts: AttemptSummary, now: datetime
) -> dict[str, Any]:  # why: JSON-shaped
    """Totals, outcome mix, rates and self-checks. Nothing here is estimated."""
    by_recipient = {s.value: n for s, n in recipients.items() if n}
    total_recipients = sum(by_recipient.values())
    disp = dict(attempts.by_disposition)
    settled = sum(disp.get(d, 0) for d in SETTLED)
    unresolved = (
        attempts.by_state.get("accepted", 0)
        + attempts.by_state.get("unknown", 0)
        + attempts.by_state.get("reserved", 0)
    )
    checks = {
        "attempts_equal_sum_of_states": attempts.total == sum(attempts.by_state.values()),
        "attempts_equal_sum_of_dispositions": attempts.total == sum(disp.values()),
        "recipients_equal_sum_of_statuses": total_recipients == sum(recipients.values()),
    }
    return {
        "campaign_id": campaign_id,
        "generated_at": now.isoformat(),
        "disposition_version": C.DISPOSITION_VERSION,
        "recipients": {"total": total_recipients, "by_status": by_recipient},
        "attempts": {
            "total": attempts.total,
            "by_state": attempts.by_state,
            "by_disposition": disp,
            "by_billing": attempts.by_billing,
            "settled": settled,
            "unresolved": unresolved,
        },
        "talk_seconds": attempts.talk_seconds,
        "rates": {
            "answer_rate": rate(disp.get("answered", 0) + disp.get("answered_short", 0), settled),
            "answered_short_rate": rate(
                disp.get("answered_short", 0), disp.get("answered", 0) + disp.get("answered_short", 0)
            ),
            "recipient_reach_rate": rate(by_recipient.get("answered", 0), total_recipients),
        },
        "notes": ["Rates exclude attempts still in flight or unknown (see attempts.unresolved)."],
        "checks": checks,
        "consistent": all(checks.values()),
    }
