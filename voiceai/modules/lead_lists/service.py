"""Lead_lists runtime: CSV-sourced campaign audiences (Feature 1, M-lead-lists).

All business logic, no HTTP types. `duplicate_option` is resolved within one
upload only — v1 has no "append to an existing list" endpoint, so a repeated
phone number can only arise from the CSV itself (the Mongo-native stand-in
for the compound-unique-index dedup a Postgres design would use).

`materialize_entries` is the one surface `voiceai.platform` calls into
(never the reverse — `voiceai.platform` is legacy from this module's side of
the AGENTS.md §3.1 layer contract). It returns plain dicts, not a `BatchEntry`
model, so this module never imports the legacy `platform` package.
"""

from __future__ import annotations

import logging
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.common.pagination import Page, PaginationParams
from voiceai.modules.lead_lists import constants as C
from voiceai.modules.lead_lists.errors import LeadListConflictError, LeadListInvalidError, LeadNotFoundError
from voiceai.modules.lead_lists.exceptions import ensure_lead_list_found
from voiceai.modules.lead_lists.models import CampaignLead, LeadList
from voiceai.modules.lead_lists.repository import LeadListsRepository
from voiceai.modules.lead_lists.schemas import LeadCreate, LeadUpdate
from voiceai.modules.lead_lists.static_methods import mapping_targets_phone, parsed_rows_from_csv
from voiceai.modules.lead_lists.utils import new_campaign_lead, new_lead_list

__all__ = ["LeadListsService"]

logger: logging.Logger = get_logger(C.MODULE_NAME)


def _deduped_rows(rows: list[dict[str, Any]], duplicate_option: str) -> list[dict[str, Any]]:
    """Resolve repeated phones within one parsed CSV per `duplicate_option`.

    Args:
        rows: Parsed rows, file order.
        duplicate_option: `"skip"` keeps the first occurrence of a phone,
            `"overwrite"` keeps the last, `"clone"` keeps every row.

    Returns:
        The rows to persist, in file order (clone: unchanged; skip/overwrite:
        one row per distinct phone).
    """
    if duplicate_option == "clone":
        return rows
    by_phone: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        phone = row["phone"]
        if phone not in by_phone:
            order.append(phone)
        if duplicate_option == "overwrite" or phone not in by_phone:
            by_phone[phone] = row
    return [by_phone[phone] for phone in order]


class LeadListsService:
    """Serve CSV-uploaded campaign audiences and their materialization into dial batches.

    Args:
        repository: The `lead_lists` + `campaign_leads` collections (tenant-scoped
            views — the container binds the request tenant, never the caller).
    """

    def __init__(self, repository: LeadListsRepository) -> None:
        self._repository = repository

    async def create_from_csv(
        self,
        name: str,
        csv_text: str,
        field_mapping: dict[str, str],
        duplicate_option: str,
        user_id: str | None,
    ) -> LeadList:
        """Validate, parse and persist one CSV upload as a new lead list.

        Args:
            name: Caller-chosen label.
            csv_text: The decoded CSV text, header row first.
            field_mapping: CSV column name -> target (`"phone"` mandatory).
            duplicate_option: How repeated phones in this CSV are resolved.
            user_id: Acting user for the audit fields, when known.

        Returns:
            The persisted list header (`lead_count` reflects the deduped rows).

        Raises:
            LeadListInvalidError: `field_mapping` maps no column to `"phone"`,
                the CSV has no data rows, or it exceeds `MAX_CSV_ROWS`.
        """
        if not mapping_targets_phone(field_mapping):
            raise LeadListInvalidError(C.CSV_MAPPING_MISSING_PHONE_MESSAGE)
        rows = parsed_rows_from_csv(csv_text, field_mapping)
        if not rows:
            raise LeadListInvalidError(C.CSV_EMPTY_MESSAGE)
        if len(rows) > C.MAX_CSV_ROWS:
            raise LeadListInvalidError(C.CSV_TOO_LARGE_MESSAGE, details={"rows": len(rows)})
        deduped = _deduped_rows(rows, duplicate_option)
        lead_list = new_lead_list(name, field_mapping, duplicate_option)
        lead_list.lead_count = len(deduped)
        lead_list.created_by = user_id
        lead_list.updated_by = user_id
        stored = await self._repository.save_lead_list(lead_list)
        for row in deduped:
            await self._repository.save_lead(new_campaign_lead(stored.list_id, row))
        logger.info("lead list created list_id=%s rows=%d", stored.list_id, len(deduped))
        return stored

    async def list_lead_lists(self) -> list[LeadList]:
        """Return this tenant's lead lists, oldest first."""
        return list(await self._repository.list_lead_lists())

    async def get_lead_list(self, list_id: str) -> LeadList:
        """Resolve one list by natural key.

        Raises:
            LeadListNotFoundError: Unknown or foreign list.
        """
        return ensure_lead_list_found(await self._repository.get_lead_list(list_id), list_id)

    async def delete_lead_list(self, list_id: str, user_id: str | None) -> None:
        """Soft-delete one list and cascade to its leads (application-level).

        Raises:
            LeadListNotFoundError: Unknown or foreign list.
        """
        await self.get_lead_list(list_id)
        await self._repository.delete_leads_for_list(list_id, user_id=user_id)
        await self._repository.delete_lead_list(list_id, user_id=user_id)
        logger.info("lead list deleted list_id=%s", list_id)

    async def list_leads(self, list_id: str, params: PaginationParams) -> Page[CampaignLead]:
        """Page one list's leads, oldest first.

        Raises:
            LeadListNotFoundError: Unknown or foreign list.
        """
        await self.get_lead_list(list_id)
        return await self._repository.list_leads(list_id, params)

    @staticmethod
    def _clean_phone(raw: str) -> str:
        phone = raw.strip()
        if sum(ch.isdigit() for ch in phone) < C.MIN_PHONE_DIGITS:
            raise LeadListInvalidError(C.LEAD_PHONE_INVALID_MESSAGE)
        return phone

    @staticmethod
    def _clean_fields(fields: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for key, value in fields.items():
            key, value = key.strip(), value.strip()
            if not key or len(key) > C.MAX_FIELD_KEY_LENGTH or len(value) > C.MAX_FIELD_VALUE_LENGTH:
                raise LeadListInvalidError(C.LEAD_FIELDS_INVALID_MESSAGE)
            if value:  # a blank value is "no field", exactly as a blank CSV cell is
                cleaned[key] = value
        if len(cleaned) > C.MAX_CUSTOM_FIELDS:
            raise LeadListInvalidError(C.LEAD_FIELDS_INVALID_MESSAGE)
        return cleaned

    async def add_lead(self, list_id: str, body: LeadCreate, user_id: str | None) -> CampaignLead:
        """Add one lead by hand; a phone already in the list is a 409 (spec 0095)."""
        lead_list = await self.get_lead_list(list_id)
        phone = self._clean_phone(body.phone)
        if await self._repository.find_lead_by_phone(list_id, phone) is not None:
            raise LeadListConflictError(C.LEAD_PHONE_DUPLICATE_MESSAGE)
        lead = new_campaign_lead(
            list_id,
            {
                "phone": phone,
                "name": (body.name or "").strip() or None,
                "custom_fields": self._clean_fields(body.custom_fields),
            },
        )
        lead.created_by = user_id
        stored = await self._repository.save_lead(lead)
        lead_list.lead_count += 1
        lead_list.updated_by = user_id
        await self._repository.update_lead_list(lead_list)
        return stored

    async def update_lead(self, list_id: str, lead_id: str, body: LeadUpdate, user_id: str | None) -> CampaignLead:
        """Edit one lead's phone, name and/or custom fields (spec 0095).

        Raises:
            LeadNotFoundError: Unknown lead, or one that belongs to another list.
            LeadListConflictError: The new phone is already another lead's in this list.
        """
        await self.get_lead_list(list_id)
        lead = await self._repository.get_lead(list_id, lead_id)
        if lead is None:
            raise LeadNotFoundError(C.LEAD_UNKNOWN_MESSAGE)
        sent = body.model_fields_set
        if "phone" in sent and body.phone is not None:
            phone = self._clean_phone(body.phone)
            other = await self._repository.find_lead_by_phone(list_id, phone)
            if other is not None and other.lead_id != lead.lead_id:
                raise LeadListConflictError(C.LEAD_PHONE_DUPLICATE_MESSAGE)
            lead.phone = phone
        if "name" in sent:
            lead.name = (body.name or "").strip() or None
        if "custom_fields" in sent and body.custom_fields is not None:
            lead.custom_fields = self._clean_fields(body.custom_fields)
        lead.updated_by = user_id
        return await self._repository.update_lead(lead)

    async def delete_lead(self, list_id: str, lead_id: str, user_id: str | None) -> None:
        """Soft-delete one lead and keep the list's count honest (spec 0095)."""
        lead_list = await self.get_lead_list(list_id)
        if await self._repository.get_lead(list_id, lead_id) is None:
            raise LeadNotFoundError(C.LEAD_UNKNOWN_MESSAGE)
        await self._repository.delete_lead(lead_id, user_id=user_id)
        lead_list.lead_count = max(0, lead_list.lead_count - 1)
        lead_list.updated_by = user_id
        await self._repository.update_lead_list(lead_list)

    async def materialize_entries(self, lead_list_ids: list[str]) -> list[dict[str, Any]]:
        """Flatten every lead of the given lists into dial-entry dicts, deduped by phone.

        The one surface `voiceai.platform`'s batch-create hook calls (never
        the reverse import). Unknown list ids are skipped rather than raised:
        a stale id in a batch-create payload should not block the batch's
        own `entries` from dialing.

        Args:
            lead_list_ids: Lists to flatten, in caller order.

        Returns:
            `{"to_number": phone, "variables": {...}}` dicts, first occurrence
            of a phone wins across all given lists (cross-list dedup; the
            caller merges this with the batch's own `entries` and re-dedups
            against those too before applying the 1000-entry cap).
        """
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        for list_id in lead_list_ids:
            for lead in await self._repository.find_leads_for_list(list_id):
                if lead.phone in seen:
                    continue
                seen.add(lead.phone)
                variables = dict(lead.custom_fields)
                if lead.name:
                    variables.setdefault("name", lead.name)
                merged.append({"to_number": lead.phone, "variables": variables})
        return merged
