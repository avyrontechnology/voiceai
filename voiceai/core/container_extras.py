"""Small per-module builder functions, split out of `container.py` to stay under its hard line ceiling.

Each import of `voiceai.core.container` below is lazy (inside the function
body, not at module scope) on purpose: it only runs once `container.py` has
finished its own import, matching the lazy-import style every builder in
that file already uses — never a load-time circular import.
"""

from __future__ import annotations

from typing import Any

__all__ = ["build_lead_lists_service", "build_widget_service"]


def build_lead_lists_service(db_client: Any) -> Any:
    """Build the lead_lists service over scoped `lead_lists`/`campaign_leads` views."""
    from voiceai.core.container import _scoped_collection
    from voiceai.database.constants import Collections
    from voiceai.modules.lead_lists.models import CampaignLead, LeadList
    from voiceai.modules.lead_lists.repository import LeadListsRepository
    from voiceai.modules.lead_lists.service import LeadListsService

    lists_view = _scoped_collection(db_client, Collections.LEAD_LISTS, LeadList)
    leads_view = _scoped_collection(db_client, Collections.CAMPAIGN_LEADS, CampaignLead)
    return LeadListsService(LeadListsRepository(lists_view, leads_view))


def build_widget_service(db_client: Any, definitions: Any) -> Any:
    """Build the widget service: `_scoped_collection`'s admin view plus a raw hash-lookup view.

    The public chat route authenticates before any tenant is known, so its
    lookup needs the bare driver repository too — never `TenantScopedRepository`.
    """
    from voiceai.core.container import _scoped_collection
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.modules.widget.models import AgentWidgetSecret
    from voiceai.modules.widget.repository import WidgetSecretsRepository
    from voiceai.modules.widget.service import WidgetService

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    unscoped = factory(db_client, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret)
    scoped = _scoped_collection(db_client, Collections.AGENT_WIDGET_SECRETS, AgentWidgetSecret)
    return WidgetService(WidgetSecretsRepository(scoped, unscoped), definitions=definitions)
