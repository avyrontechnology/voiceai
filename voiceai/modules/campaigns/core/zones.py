"""Recipient timezone resolution (plan E-10): CSV zone, else number-derived, never UTC, never a permissive guess."""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SINGLE_ZONE: dict[str, str] = {
    "91": "Asia/Kolkata",
    "44": "Europe/London",
    "971": "Asia/Dubai",
    "65": "Asia/Singapore",
    "94": "Asia/Colombo",
    "880": "Asia/Dhaka",
    "92": "Asia/Karachi",
    "977": "Asia/Kathmandu",
    "966": "Asia/Riyadh",
    "49": "Europe/Berlin",
    "33": "Europe/Paris",
    "81": "Asia/Tokyo",
    "64": "Pacific/Auckland",
}
#: Country codes spanning several zones: with no CSV zone the window must be open in EVERY candidate.
MULTI_ZONE: dict[str, tuple[str, ...]] = {
    "1": (
        "America/New_York",
        "America/Chicago",
        "America/Denver",
        "America/Los_Angeles",
        "America/Anchorage",
        "Pacific/Honolulu",
    ),
    "61": ("Australia/Sydney", "Australia/Adelaide", "Australia/Brisbane", "Australia/Darwin", "Australia/Perth"),
    "7": ("Europe/Moscow", "Asia/Yekaterinburg", "Asia/Novosibirsk", "Asia/Vladivostok"),
    "55": ("America/Sao_Paulo", "America/Manaus", "America/Noronha"),
    "52": ("America/Mexico_City", "America/Tijuana", "America/Cancun"),
}
MAX_CC_DIGITS = 3


def country_code(phone_e164: str) -> str | None:
    """Longest known country-code prefix of a `+digits` number."""
    digits = phone_e164.lstrip("+")
    for size in range(MAX_CC_DIGITS, 0, -1):
        prefix = digits[:size]
        if prefix in SINGLE_ZONE or prefix in MULTI_ZONE:
            return prefix
    return None


def valid_zone(name: str) -> bool:
    """True for an IANA zone name this runtime knows."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def candidate_zones(phone_e164: str) -> tuple[str, ...]:
    """Every zone the number could be in; empty when the country is unknown."""
    cc = country_code(phone_e164)
    if cc is None:
        return ()
    return (SINGLE_ZONE[cc],) if cc in SINGLE_ZONE else MULTI_ZONE[cc]


def resolve_zone(csv_zone: str | None, phone_e164: str) -> tuple[str | None, str]:
    """(zone to store, source). CSV wins; an unambiguous number gives its zone; ambiguous stores nothing."""
    if csv_zone:
        return csv_zone, "csv"
    zones = candidate_zones(phone_e164)
    if len(zones) == 1:
        return zones[0], "number"
    return None, "ambiguous" if zones else "unknown"
