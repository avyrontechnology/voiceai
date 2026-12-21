"""Cross-tenant, read-only DID directory for the Talko service (spec 0092).

Only ever built behind the Talko service secret. It answers "which agent owns this
number?" without a tenant on the request, so it must never reveal anything but the
routing target, and every ambiguous or foreign case looks exactly like a miss.
"""

from __future__ import annotations

from typing import Any

from voiceai.modules.numbers.errors import NumberUnassignedError
from voiceai.modules.numbers.repository import PhoneNumberRepository
from voiceai.modules.numbers.static_methods import normalize_phone_digits, resolve_payload

__all__ = ["TalkoNumberDirectory"]


class TalkoNumberDirectory:
    """Resolve a dialled DID across tenants, optionally pinned to one Talko partner."""

    def __init__(self, repository: PhoneNumberRepository) -> None:
        self._repo = repository

    async def resolve(self, number: str, partner_id: str | None) -> dict[str, Any]:
        """Return the routing body for `number`, or raise the shared miss error.

        Args:
            number: The DID in any format.
            partner_id: The Talko partner that owns the DID; when given only that partner's
                number matches, when omitted only an unambiguous single match is returned.

        Raises:
            NumberUnassignedError: Unknown, unassigned, another partner's, or ambiguous.
        """
        needle = normalize_phone_digits(number)
        wanted = (partner_id or "").strip().lower()
        matches = [
            record
            for record in await self._repo.list_all()
            if record.assigned_agent_id
            and needle
            and normalize_phone_digits(record.number) == needle
            and (not wanted or (record.talko_partner_id or "").strip().lower() == wanted)
        ]
        if len(matches) != 1:
            raise NumberUnassignedError(needle or number)
        return resolve_payload(matches[0])
