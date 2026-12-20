"""Versioned compliance pack + the pure dial-time evaluator (plan section 10, E-8/E-10/E-11)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.zones import candidate_zones, country_code
from voiceai.modules.campaigns.models import Campaign, Recipient
from voiceai.modules.campaigns.ports import Decision, DncStore

POLICY_DIR = Path(__file__).resolve().parent.parent / "policies"
SCAN_STEP = timedelta(minutes=15)
SCAN_LIMIT = 8 * 24 * 4


class CallingWindow(BaseModel):
    """Local-time calling window; `start == end` means closed, `start > end` crosses midnight."""

    model_config = ConfigDict(extra="forbid")

    start: str
    end: str


class PolicyPack(BaseModel):
    """One country pack, validated at load. Rules are data: a new rule is a new pack version, not a deploy."""

    model_config = ConfigDict(extra="forbid")

    version: str
    countries: list[str]
    calling_window: CallingWindow
    promotional_requires_consent: bool = True


def load_pack(name: str = C.DEFAULT_POLICY_PACK) -> PolicyPack:
    """Load and validate a shipped pack by name."""
    return PolicyPack.model_validate(json.loads((POLICY_DIR / f"{name}.json").read_text(encoding="utf-8")))


def _t(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def narrowed(pack: PolicyPack, campaign: Campaign) -> tuple[time, time]:
    """Pack window, optionally narrowed (never widened) by the campaign. Crossing windows are not narrowed."""
    start, end = _t(pack.calling_window.start), _t(pack.calling_window.end)
    if campaign.window_start and campaign.window_end and start < end:
        cs, ce = _t(campaign.window_start), _t(campaign.window_end)
        start, end = max(start, cs), min(end, ce)
    return start, end


def is_open(now: datetime, zones: tuple[str, ...], start: time, end: time) -> bool:
    """Open only if the window is open in every zone (most restrictive intersection)."""
    if start == end or not zones:
        return False
    for zone in zones:
        local = now.astimezone(ZoneInfo(zone)).time().replace(second=0, microsecond=0)
        inside = start <= local < end if start < end else (local >= start or local < end)
        if not inside:
            return False
    return True


def next_open(now: datetime, zones: tuple[str, ...], start: time, end: time) -> datetime | None:
    """First 15-minute step at which the window is open everywhere (DST-safe, bounded scan)."""
    probe = now
    for _ in range(SCAN_LIMIT):
        probe += SCAN_STEP
        if is_open(probe, zones, start, end):
            return probe
    return None


@dataclass
class PackPolicy:
    """`CompliancePolicy` over a pack and the tenant's DNC list. Order: country, DNC, consent, window."""

    pack: PolicyPack
    dnc: DncStore

    async def evaluate(self, campaign: Campaign, recipient: Recipient, now: datetime) -> Decision:
        """Decide what the dialer may do with this recipient right now."""
        if country_code(recipient.phone_e164) not in self.pack.countries:
            return Decision("skip", reason=C.SKIP_UNSUPPORTED_COUNTRY)
        if not campaign.tenant_id:
            return Decision("skip", reason=C.SKIP_NO_TENANT)  # fail closed: no tenant means no DNC scope
        if await self.dnc.contains(campaign.tenant_id, recipient.phone_e164):
            return Decision("dnc", reason=C.SKIP_DNC)
        if (
            self.pack.promotional_requires_consent
            and campaign.purpose == C.PURPOSE_PROMOTIONAL
            and not (recipient.consent_source and recipient.consent_at)
        ):
            return Decision("skip", reason=C.SKIP_CONSENT)
        zones = (recipient.timezone,) if recipient.timezone else candidate_zones(recipient.phone_e164)
        start, end = narrowed(self.pack, campaign)
        if is_open(now, zones, start, end):
            return Decision("allow")
        until = next_open(now, zones, start, end)
        return Decision("defer", until=until) if until else Decision("skip", reason=C.SKIP_NO_WINDOW)
