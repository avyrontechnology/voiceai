"""Pure transition tables for campaigns and recipients (plan 3.2). Illegal -> caller raises 409."""

from __future__ import annotations

from voiceai.modules.campaigns.constants import CampaignStatus, RecipientStatus

C = CampaignStatus
R = RecipientStatus

CAMPAIGN_TRANSITIONS: dict[CampaignStatus, frozenset[CampaignStatus]] = {
    C.DRAFT: frozenset({C.SCHEDULED, C.RUNNING, C.STOPPED}),
    C.SCHEDULED: frozenset({C.RUNNING, C.PAUSED, C.STOPPED, C.DRAFT}),
    C.RUNNING: frozenset({C.PAUSED, C.COMPLETED, C.STOPPED, C.BLOCKED_NO_FUNDS}),
    C.PAUSED: frozenset({C.RUNNING, C.STOPPED}),
    C.BLOCKED_NO_FUNDS: frozenset({C.RUNNING, C.PAUSED, C.STOPPED}),
    C.COMPLETED: frozenset(),
    C.STOPPED: frozenset(),
}

RECIPIENT_TRANSITIONS: dict[RecipientStatus, frozenset[RecipientStatus]] = {
    R.PENDING: frozenset({R.LEASED, R.SKIPPED}),
    R.LEASED: frozenset({R.PENDING, R.DIALING, R.SKIPPED, R.FAILED}),
    R.DIALING: frozenset({R.AWAITING_OUTCOME, R.FAILED}),
    R.AWAITING_OUTCOME: frozenset({R.ANSWERED, R.RETRY_WAIT, R.FAILED, R.EXHAUSTED, R.DNC}),
    R.RETRY_WAIT: frozenset({R.PENDING}),
    R.ANSWERED: frozenset(),
    R.FAILED: frozenset(),
    R.DNC: frozenset(),
    R.EXHAUSTED: frozenset(),
    R.SKIPPED: frozenset(),
}

TERMINAL_RECIPIENT = frozenset(s for s, nxt in RECIPIENT_TRANSITIONS.items() if not nxt)


def can_transition_campaign(current: CampaignStatus, target: CampaignStatus) -> bool:
    """True when `current -> target` is a legal campaign transition."""
    return target in CAMPAIGN_TRANSITIONS[current]


def can_transition_recipient(current: RecipientStatus, target: RecipientStatus) -> bool:
    """True when `current -> target` is a legal recipient transition."""
    return target in RECIPIENT_TRANSITIONS[current]
