"""LeadListsService units over the real repository on an in-memory database.

No container, no network (chat/test_service.py precedent): the repository is
the real `LeadListsRepository` over `InMemoryRepository`, so the natural-key
pin and the per-list scan run for real. No tenant filter above the driver —
each test is single-tenant.
"""

from __future__ import annotations

import pytest

from voiceai.common.pagination import PaginationParams
from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules.lead_lists.errors import LeadListInvalidError, LeadListNotFoundError
from voiceai.modules.lead_lists.models import CampaignLead, LeadList
from voiceai.modules.lead_lists.repository import LeadListsRepository
from voiceai.modules.lead_lists.service import LeadListsService

USER_ID = "u-1"
UNKNOWN_LIST_ID = "ll_00000000"
PHONE_MAPPING = {"Mobile": "phone", "Full Name": "name"}


def _service() -> LeadListsService:
    db = InMemoryDatabase()
    repository = LeadListsRepository(
        InMemoryRepository(db, Collections.LEAD_LISTS, LeadList),
        InMemoryRepository(db, Collections.CAMPAIGN_LEADS, CampaignLead),
    )
    return LeadListsService(repository)


async def test_create_from_csv_persists_the_list_and_its_leads() -> None:
    service = _service()
    csv_text = "Mobile,Full Name\n+911111111111,Asha\n+912222222222,Bala\n"
    created = await service.create_from_csv("Diwali leads", csv_text, PHONE_MAPPING, "skip", USER_ID)
    assert created.lead_count == 2
    assert created.created_by == USER_ID
    page = await service.list_leads(created.list_id, PaginationParams(page=1, page_size=20))
    assert sorted(lead.phone for lead in page.items) == ["+911111111111", "+912222222222"]


async def test_create_from_csv_without_a_phone_column_fails_closed() -> None:
    service = _service()
    with pytest.raises(LeadListInvalidError):
        await service.create_from_csv("No phone", "Full Name\nAsha\n", {"Full Name": "name"}, "skip", USER_ID)


async def test_create_from_csv_with_no_data_rows_fails_closed() -> None:
    service = _service()
    with pytest.raises(LeadListInvalidError):
        await service.create_from_csv("Empty", "Mobile\n", {"Mobile": "phone"}, "skip", USER_ID)


async def test_duplicate_option_skip_keeps_the_first_row() -> None:
    service = _service()
    csv_text = "Mobile,Full Name\n+911111111111,First\n+911111111111,Second\n"
    created = await service.create_from_csv("Dupes", csv_text, PHONE_MAPPING, "skip", USER_ID)
    assert created.lead_count == 1
    page = await service.list_leads(created.list_id, PaginationParams(page=1, page_size=20))
    assert page.items[0].name == "First"


async def test_duplicate_option_overwrite_keeps_the_last_row() -> None:
    service = _service()
    csv_text = "Mobile,Full Name\n+911111111111,First\n+911111111111,Second\n"
    created = await service.create_from_csv("Dupes", csv_text, PHONE_MAPPING, "overwrite", USER_ID)
    assert created.lead_count == 1
    page = await service.list_leads(created.list_id, PaginationParams(page=1, page_size=20))
    assert page.items[0].name == "Second"


async def test_duplicate_option_clone_keeps_every_row() -> None:
    service = _service()
    csv_text = "Mobile,Full Name\n+911111111111,First\n+911111111111,Second\n"
    created = await service.create_from_csv("Dupes", csv_text, PHONE_MAPPING, "clone", USER_ID)
    assert created.lead_count == 2


async def test_get_lead_list_unknown_id_is_not_found() -> None:
    service = _service()
    with pytest.raises(LeadListNotFoundError):
        await service.get_lead_list(UNKNOWN_LIST_ID)


async def test_delete_lead_list_cascades_to_its_leads() -> None:
    service = _service()
    created = await service.create_from_csv(
        "To delete", "Mobile\n+911111111111\n", {"Mobile": "phone"}, "skip", USER_ID
    )
    await service.delete_lead_list(created.list_id, USER_ID)
    with pytest.raises(LeadListNotFoundError):
        await service.get_lead_list(created.list_id)
    # The cascade deactivates every lead too — listing its leads 404s with the list.
    with pytest.raises(LeadListNotFoundError):
        await service.list_leads(created.list_id, PaginationParams(page=1, page_size=20))


async def test_delete_lead_list_unknown_id_is_not_found() -> None:
    service = _service()
    with pytest.raises(LeadListNotFoundError):
        await service.delete_lead_list(UNKNOWN_LIST_ID, USER_ID)


async def test_materialize_entries_dedups_by_phone_across_lists() -> None:
    service = _service()
    first = await service.create_from_csv(
        "List A", "Mobile,Full Name\n+911111111111,Asha\n", PHONE_MAPPING, "skip", USER_ID
    )
    second = await service.create_from_csv(
        "List B",
        "Mobile,Full Name\n+911111111111,Duplicate\n+912222222222,Bala\n",
        PHONE_MAPPING,
        "skip",
        USER_ID,
    )
    entries = await service.materialize_entries([first.list_id, second.list_id])
    assert sorted(entry["to_number"] for entry in entries) == ["+911111111111", "+912222222222"]
    # First list wins the collision (Asha, not "Duplicate").
    by_phone = {entry["to_number"]: entry for entry in entries}
    assert by_phone["+911111111111"]["variables"]["name"] == "Asha"


async def test_materialize_entries_skips_unknown_list_ids() -> None:
    service = _service()
    entries = await service.materialize_entries([UNKNOWN_LIST_ID])
    assert entries == []


async def test_materialize_entries_carries_custom_fields_as_variables() -> None:
    service = _service()
    created = await service.create_from_csv(
        "With city",
        "Mobile,Full Name,City\n+911111111111,Asha,Pune\n",
        {"Mobile": "phone", "Full Name": "name", "City": "city"},
        "skip",
        USER_ID,
    )
    entries = await service.materialize_entries([created.list_id])
    assert entries == [{"to_number": "+911111111111", "variables": {"city": "Pune", "name": "Asha"}}]
