"""Lead_lists persistence over the `lead_lists` + `campaign_leads` collections.

Tenant-scoped rows: both natural keys (`list_id`, `lead_id`) are pinned to the
documents' `id` on write, exactly like `ChatSessionsRepository`. A list
delete cascades to its leads at the application level (soft_delete each row)
since no ORM/FK cascade exists anywhere in this codebase.
"""

from __future__ import annotations

from collections.abc import Sequence

from voiceai.common.pagination import Page, PaginationParams
from voiceai.database.repository import BaseRepository, walk_pages
from voiceai.modules.lead_lists import constants as C
from voiceai.modules.lead_lists.models import CampaignLead, LeadList

__all__ = ["LeadListsRepository"]


class LeadListsRepository:
    """`LeadList` + `CampaignLead` storage: natural-key reads plus per-list scans.

    Args:
        lists: The `lead_lists` collection behind `BaseRepository` (tenant-scoped
            view — the container binds the request tenant, never the caller).
        leads: The `campaign_leads` collection, same scoping.
    """

    def __init__(self, lists: BaseRepository[LeadList], leads: BaseRepository[CampaignLead]) -> None:
        self._lists = lists
        self._leads = leads

    async def save_lead_list(self, lead_list: LeadList) -> LeadList:
        """Insert or replace one list header, pinned to its natural key."""
        lead_list.id = lead_list.list_id
        return await self._lists.insert(lead_list)

    async def get_lead_list(self, list_id: str) -> LeadList | None:
        """Return the active list header for a natural key, or `None`."""
        return await self._lists.get(list_id)

    async def list_lead_lists(self) -> Sequence[LeadList]:
        """Return every active list header for this tenant, oldest first."""
        return [row async for row in walk_pages(self._lists)]

    async def delete_lead_list(self, list_id: str, *, user_id: str | None = None) -> bool:
        """Soft-delete one list header. Callers cascade to its leads separately."""
        return await self._lists.soft_delete(list_id, user_id=user_id)

    async def save_lead(self, lead: CampaignLead) -> CampaignLead:
        """Insert or replace one lead row, pinned to its natural key."""
        lead.id = lead.lead_id
        return await self._leads.insert(lead)

    async def get_lead(self, lead_list_id: str, lead_id: str) -> CampaignLead | None:
        """One active lead, only when it belongs to `lead_list_id`."""
        lead = await self._leads.get(lead_id)
        return lead if lead is not None and lead.lead_list_id == lead_list_id else None

    async def find_lead_by_phone(self, lead_list_id: str, phone: str) -> CampaignLead | None:
        """The list's active lead dialled at exactly `phone`, if any."""
        page = await self._leads.list_where(
            {C.LEAD_LIST_ID_FIELD: lead_list_id, C.PHONE_FIELD: phone}, PaginationParams(page=1, page_size=1)
        )
        return page.items[0] if page.items else None

    async def update_lead(self, lead: CampaignLead) -> CampaignLead:
        """Persist an edited lead."""
        return await self._leads.update(lead)

    async def delete_lead(self, lead_id: str, *, user_id: str | None = None) -> bool:
        """Soft-delete one lead."""
        return await self._leads.soft_delete(lead_id, user_id=user_id)

    async def update_lead_list(self, lead_list: LeadList) -> LeadList:
        """Persist a list header change (the denormalised count)."""
        return await self._lists.update(lead_list)

    async def list_leads(self, lead_list_id: str, params: PaginationParams) -> Page[CampaignLead]:
        """Page one list's leads, oldest first."""
        return await self._leads.list_where({C.LEAD_LIST_ID_FIELD: lead_list_id}, params)

    async def find_leads_for_list(self, lead_list_id: str) -> Sequence[CampaignLead]:
        """Return every active lead of one list — the materialization read.

        Walks every page (spec 0050) rather than windowing a bounded lookup,
        so a list past `MAX_PAGE_SIZE` rows is not silently truncated here.
        """
        return [row async for row in walk_pages(self._leads, {C.LEAD_LIST_ID_FIELD: lead_list_id})]

    async def delete_leads_for_list(self, lead_list_id: str, *, user_id: str | None = None) -> int:
        """Soft-delete every lead of one list (the application-level cascade).

        Returns:
            How many rows this call deactivated.
        """
        rows = await self.find_leads_for_list(lead_list_id)
        deleted = 0
        for row in rows:
            if row.id and await self._leads.soft_delete(row.id, user_id=user_id):
                deleted += 1
        return deleted
