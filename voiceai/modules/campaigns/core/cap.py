"""Daily call cap: which local day a moment falls on, and when the next one starts.

Pure functions, no I/O. The zone is the campaign's `cap_timezone`; an unknown name falls back to the default
rather than failing a dial, because the cap must never be the reason calls stop working altogether.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from voiceai.modules.campaigns import constants as C


def cap_zone(name: str) -> ZoneInfo:
    """The named zone, or the default one when the name is not known to this server."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo(C.DEFAULT_CAP_TIMEZONE)


def local_day(now: datetime, zone: ZoneInfo) -> str:
    """`YYYY-MM-DD` of `now` in `zone` (a naive `now` is read as UTC)."""
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return aware.astimezone(zone).date().isoformat()


def next_day_start(now: datetime, zone: ZoneInfo) -> datetime:
    """The next local midnight after `now`, in UTC (always strictly later than `now`)."""
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    tomorrow = aware.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time.min, tzinfo=zone).astimezone(timezone.utc)
