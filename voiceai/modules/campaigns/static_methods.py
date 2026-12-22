"""Pure row transforms for the service (no I/O, no clock)."""

from __future__ import annotations

from voiceai.modules.campaigns import constants as C


def split_complete_utf8(data: bytes) -> tuple[str, bytes]:
    """Decode as much of `data` as is whole UTF-8; return (text, undecodable tail <= 3 bytes)."""
    try:
        return data.decode("utf-8"), b""
    except UnicodeDecodeError as exc:
        if exc.start < len(data) - C.UTF8_TAIL_BYTES:
            raise
        return data[: exc.start].decode("utf-8"), data[exc.start :]


def tenant_allowed(setting: str, tenant_id: str) -> bool:
    """True when `tenant_id` is in the comma-separated allowlist, or the list is `*`."""
    allowed = {part.strip() for part in setting.split(",") if part.strip()}
    return C.WILDCARD in allowed or tenant_id in allowed


def action_target(action: str) -> tuple[frozenset[C.CampaignStatus], C.CampaignStatus]:
    """Allowed source statuses and the target status for a lifecycle action."""
    cs = C.CampaignStatus
    table = {
        "start": (frozenset({cs.DRAFT, cs.SCHEDULED}), cs.RUNNING),
        "pause": (frozenset({cs.RUNNING, cs.SCHEDULED}), cs.PAUSED),
        "resume": (frozenset({cs.PAUSED, cs.BLOCKED_NO_FUNDS}), cs.RUNNING),
        "schedule": (frozenset({cs.DRAFT}), cs.SCHEDULED),
        "unschedule": (frozenset({cs.SCHEDULED}), cs.DRAFT),
        "stop": (frozenset({cs.DRAFT, cs.SCHEDULED, cs.RUNNING, cs.PAUSED, cs.BLOCKED_NO_FUNDS}), cs.STOPPED),
    }
    return table[action]
