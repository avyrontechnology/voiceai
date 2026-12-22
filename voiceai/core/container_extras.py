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


_CAMPAIGN_MEMORY: Any = None


def build_campaigns_service(environment: Any, db_client: Any, auth_store: Any) -> Any:
    """Build the campaigns service (spec 0084).

    Memory backend: one process-wide in-memory repository (dev/tests). Mongo backend: durable stores.
    Any other backend answers 503, so campaigns are never silently kept in process memory.
    """
    global _CAMPAIGN_MEMORY
    from voiceai.modules.campaigns.adapters.auth_partner import AuthStorePartnerResolver
    from voiceai.modules.campaigns.adapters.memory import (
        MemoryAttemptStore,
        MemoryCampaignStore,
        MemoryDailyCounter,
        MemoryDncStore,
        MemoryRecipientStore,
        MemoryUploadStore,
    )
    from voiceai.modules.campaigns.adapters.system import SystemClock, UnavailableStore, UuidIds
    from voiceai.modules.campaigns.adapters.wallet_billing import build_wallet_billing
    from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor
    from voiceai.modules.campaigns.repository import CampaignsRepository
    from voiceai.modules.campaigns.service import CampaignsService

    if environment.db_backend == "memory":
        if _CAMPAIGN_MEMORY is None:
            _CAMPAIGN_MEMORY = CampaignsRepository(
                MemoryCampaignStore(),
                MemoryRecipientStore(),
                MemoryAttemptStore(),
                MemoryUploadStore(),
                MemoryDncStore(),
                MemoryDailyCounter(),
            )
        repo = _CAMPAIGN_MEMORY
    elif environment.db_backend == "mongo":
        from voiceai.modules.campaigns.adapters.mongo import (
            MongoAttemptStore,
            MongoCampaignStore,
            MongoDailyCounter,
            MongoDncStore,
            MongoIndexes,
            MongoRecipientStore,
            MongoUploadStore,
        )

        ix = MongoIndexes(db_client)
        repo = CampaignsRepository(
            MongoCampaignStore(db_client, ix),
            MongoRecipientStore(db_client, ix),
            MongoAttemptStore(db_client, ix),
            MongoUploadStore(db_client, ix),
            MongoDncStore(db_client, ix),
            MongoDailyCounter(db_client, ix),
        )
    else:
        gone: Any = UnavailableStore()
        repo = CampaignsRepository(gone, gone, gone, gone, gone)
    clock = SystemClock()
    secrets = tuple(x.strip() for x in environment.campaign_outcome_secrets.split(",") if x.strip())
    outcomes = OutcomeProcessor(repo.attempts, repo.recipients, repo.campaigns, build_wallet_billing(), clock)
    return CampaignsService(
        repo,
        clock,
        UuidIds(),
        environment.campaigns_v2_tenants,
        AuthStorePartnerResolver(auth_store),
        outcomes,
        secrets,
    )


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
