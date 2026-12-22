"""Mapping helpers: models into wire shapes."""

from __future__ import annotations

from typing import Any

from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.schemas import AttemptView, CampaignView, RecipientView


def wire_campaign(
    campaign: Campaign,
    counts: dict[str, int] | None = None,
    eta: dict[str, float] | None = None,
    daily_calls_today: int | None = None,
) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one campaign for a response."""
    view = CampaignView.model_validate(campaign)
    view.counts, view.eta, view.daily_calls_today = counts or {}, eta, daily_calls_today
    return view.model_dump(mode="json")


def wire_recipient(recipient: Recipient) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one recipient for a response."""
    return RecipientView.model_validate(recipient).model_dump(mode="json")


def wire_attempt(attempt: Attempt) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
    """Shape one attempt for the per-recipient timeline."""
    return AttemptView.model_validate(attempt).model_dump(mode="json")
