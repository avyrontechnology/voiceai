"""The dependency-injection container (AGENTS.md rule 9).

We use `dependency_injector` for declarative dependency management.
"""

from __future__ import annotations

from typing import Any, Final

from dependency_injector import containers, providers

from voiceai.common.datetime_utils import utc_now
from voiceai.common.logger import configure_logging, get_logger
from voiceai.common.security import redact_secrets
from voiceai.common.tenancy import current_tenant
from voiceai.core.container_extras import build_campaigns_service, build_lead_lists_service, build_widget_service
from voiceai.core.container_orchestration import build_orchestration_service
from voiceai.core.db import create_db
from voiceai.core.environment import Environment, get_environment
from voiceai.core.redis import create_redis, create_redis_cache
from voiceai.core.resilience import TaskRegistry

__all__ = ["VoiceAIContainer", "aclose_container", "build_container"]

_LOGGER_MODULE: Final[str] = "core.container"
_MISSING_CONTAINER_MESSAGE: Final[str] = "Application state has no container; build the app with create_app()"
_LOG_CONTAINER_BUILT: Final[str] = "container built: %s"
_SENSITIVE_ENV_FIELDS: Final[set[str]] = {
    "redis_url",
    "redis_cache_url",
    "redis_broker_url",
    "redis_result_url",
    "db_url",
    "mongo_url",
    "jwt_private_key",
    "jwt_public_key",
    "vault_master_key",
    "twilio_auth_token",
}


async def _close_client(client: Any) -> None:
    """Close a client that may expose `aclose()`, `close()`, or neither."""
    closer = getattr(client, "aclose", None) or getattr(client, "close", None)
    if closer is None:
        return
    try:
        result = closer()
        if hasattr(result, "__await__"):
            await result
    except Exception as exc:
        get_logger(_LOGGER_MODULE).warning("client close failed (%s)", type(exc).__name__)


def _auth_repositories(db_client: Any) -> dict[str, Any]:
    """Build one repository per auth collection on the deployment's database.

    The auth store is the tenant-*discovery* layer (credential → tenant), so its
    reads must precede any tenant binding: every collection here goes through
    `system_scope`, and the auth *service* enforces org boundaries above it
    (spec 0020, M1b). Each `system_scope` call below is an allowlisted sentinel
    entry, not a quiet default.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        Repositories keyed for `MongoAuthStore`'s constructor.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.auth.models.apikey import ApiKey
    from voiceai.modules.auth.models.audit import AuthEvent
    from voiceai.modules.auth.models.invite import Invite
    from voiceai.modules.auth.models.membership import Membership
    from voiceai.modules.auth.models.organization import Organization
    from voiceai.modules.auth.models.revoked import RevokedToken
    from voiceai.modules.auth.models.session import SessionRecord
    from voiceai.modules.auth.models.team import Team
    from voiceai.modules.auth.models.tenant import Tenant
    from voiceai.modules.auth.models.user import User

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    system = TenantScopedRepository.system_scope
    return {
        "users": system(factory(db_client, Collections.USERS, User)),
        "sessions": system(factory(db_client, Collections.SESSIONS, SessionRecord)),
        "invites": system(factory(db_client, Collections.INVITES, Invite)),
        "keys": system(factory(db_client, Collections.API_KEYS, ApiKey)),
        "events": system(factory(db_client, Collections.AUTH_EVENTS, AuthEvent)),
        "revoked": system(factory(db_client, Collections.REVOKED_TOKENS, RevokedToken)),
        "tenants": system(factory(db_client, Collections.TENANTS, Tenant)),
        "organizations": system(factory(db_client, Collections.ORGANIZATIONS, Organization)),
        "teams": system(factory(db_client, Collections.TEAMS, Team)),
        "memberships": system(factory(db_client, Collections.MEMBERSHIPS, Membership)),
    }


def create_auth_store(db_client: Any, cache_client: Any) -> Any:
    """Build the greenfield auth store: Atlas (or memory) truth, Redis TTL cache (T2).

    The legacy `MemoryStore`/`RedisStore` selection is retired (spec 0006 E1
    superseded; the Redis store itself is gone since spec 0048).
    """
    from voiceai.modules.auth.repository import MongoAuthStore

    return MongoAuthStore(cache=cache_client, **_auth_repositories(db_client))


def create_platform_store(db_client: Any, auth_store: Any) -> Any:
    """Build the legacy platform store over the greenfield repositories (spec 0048, Slice A).

    One `PlatformRow` repository per bridge collection on the deployment's driver; the
    auth families ride on `auth_store`. Safe as a singleton: the store reads the ambient
    tenant on every call, never at construction (unlike `_scoped_collection`).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        auth_store: The container's `MongoAuthStore`.

    Returns:
        A `RepositoryPlatformStore` serving the frozen platform routers.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.platform.repository_store import PLATFORM_COLLECTIONS, PlatformRow, RepositoryPlatformStore

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    repositories = {collection: factory(db_client, collection, PlatformRow) for collection in PLATFORM_COLLECTIONS}
    return RepositoryPlatformStore(auth_store, repositories)


def _build_auth_service(auth_store: Any, environment: Any) -> Any:
    from voiceai.modules.auth.repos.mongo_user_repo import MongoUserRepo
    from voiceai.modules.auth.service import AuthService
    from voiceai.modules.auth.service_base import JwtSettings
    from voiceai.modules.auth.services.token_service import DefaultTokenService

    jwt = None
    if environment.jwt_enabled:
        jwt = JwtSettings(
            private_key=environment.jwt_private_key,
            public_key=environment.jwt_public_key,
            issuer=environment.jwt_issuer,
            audience=environment.jwt_audience,
            access_ttl_s=environment.jwt_access_ttl_s,
            refresh_ttl_s=environment.jwt_refresh_ttl_s,
        )
    tokens = DefaultTokenService(jwt=jwt, store=auth_store)
    users = MongoUserRepo(auth_store.user_repository)
    return AuthService(auth_store, jwt=jwt, tokens=tokens, users=users)


def _build_token_service(auth_store: Any, environment: Any) -> Any:
    """Build the default token service (JWT mint/verify)."""
    from voiceai.modules.auth.service_base import JwtSettings
    from voiceai.modules.auth.services.token_service import DefaultTokenService

    jwt = None
    if environment.jwt_enabled:
        jwt = JwtSettings(
            private_key=environment.jwt_private_key,
            public_key=environment.jwt_public_key,
            issuer=environment.jwt_issuer,
            audience=environment.jwt_audience,
            access_ttl_s=environment.jwt_access_ttl_s,
            refresh_ttl_s=environment.jwt_refresh_ttl_s,
        )
    return DefaultTokenService(jwt=jwt, store=auth_store)


def _build_user_repo(auth_store: Any) -> Any:
    """Build the Mongo user repository."""
    from voiceai.modules.auth.repos.mongo_user_repo import MongoUserRepo

    return MongoUserRepo(auth_store.user_repository)


def _build_console_identity_resolver(redis_cache: Any, auth_service: Any, environment: Any = None) -> Any:
    """Expose combined local + console-delegated credential -> (context, principal) resolution.

    What `ConsoleAuthMiddleware` (the sole identity middleware as of the
    Phase D cutover) resolves every request through. Reuses the same
    lazily-imported module singleton the existing ``TALKO_CENTRAL_LOGIN``
    bridge already uses for console-core gRPC, so there is exactly one
    client instance regardless.

    ``auth_service`` is wired in as ``ConsolePrincipalResolver``'s local
    fallback (see that module's docstring for why it's needed — a session
    cookie and a locally-minted bearer JWT can never resolve via
    console-core alone).

    Args:
        redis_cache: The shared TTL-cache client (``None`` disables
            caching, not the resolver itself — ValidateToken is just
            called on every request instead of only on a cache miss).
        auth_service: The composed local auth service, tried before
            console-core for every credential shape.

    Returns:
        A ``ConsolePrincipalResolver`` bound ``resolve_request_identity``.
    """
    from voiceai.modules.auth.adapters.console_grpc import (
        get_api_key_service_client,
        get_talko_auth_service_client,
    )
    from voiceai.modules.auth.console_identity import ConsolePrincipalResolver

    resolver = ConsolePrincipalResolver(
        get_talko_auth_service_client(),
        redis_cache,
        get_api_key_service_client(),
        auth_service,
        tenant_bridge=bool(getattr(environment, "console_tenant_bridge", False)),
    )
    return resolver.resolve_request_identity


def _build_health_repository(cache_client: Any, db_client: Any) -> Any:
    """Build the health probes over the clients the app actually uses (spec 0053).

    The Redis the single app talks to is the cache client (`redis_cache`:
    `REDIS_CACHE_URL`, legacy `REDIS_URL` fallback), so readiness pings that one —
    never the legacy single-URL `redis_client`, which would read "not configured"
    on the documented production config or ping a server the app does not call.

    Args:
        cache_client: The container's `redis_cache` binding, or `None` when no
            cache URL is effective (the probe then reports SKIPPED).
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `HealthRepository` probing exactly those two clients.
    """
    from voiceai.modules.health.repository import HealthRepository

    return HealthRepository(redis_client=cache_client, db_client=db_client)


def _build_health_service(repo: Any, logger: Any, started_at: Any) -> Any:
    from voiceai.modules.health.service import HealthService

    return HealthService(repo=repo, logger=logger, started_at=started_at)


def _scoped_collection(db_client: Any, collection: Any, model: Any) -> Any:
    """Build one collection repository pinned to the ambient request tenant.

    Called from per-request (Factory) providers only: the tenant is read at
    construction, so a Singleton must never be built through here (it would pin
    the first request's tenant forever). Outside a bound tenant this fails
    loudly instead of serving cross-tenant rows (spec 0020, M1b).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        collection: The `Collections` member the repository owns.
        model: The `BaseFields` document type stored there.

    Returns:
        A `TenantScopedRepository` over the deployment's driver repository.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    inner = factory(db_client, collection, model)
    return TenantScopedRepository(inner, current_tenant().tenant_id, collection)


def _build_agent_definitions(db_client: Any) -> Any:
    from voiceai.database.constants import Collections
    from voiceai.modules.agents.models.definition import AgentDefinition
    from voiceai.modules.agents.repository import MongoAgentDefinitions

    return MongoAgentDefinitions(_scoped_collection(db_client, Collections.AGENTS, AgentDefinition))


def _build_agent_prompt_store(db_client: Any) -> Any:
    from voiceai.database.constants import Collections
    from voiceai.modules.agents.models.prompts import AgentPrompts
    from voiceai.modules.agents.repository import MongoAgentPrompts

    return MongoAgentPrompts(_scoped_collection(db_client, Collections.AGENT_PROMPTS, AgentPrompts))


def _build_agent_service(definitions: Any, prompt_store: Any, catalog: Any, tools: Any) -> Any:
    from voiceai.modules.agents.adapters.llm import (
        EXTRACTION_SYSTEM_PROMPT,
        ensure_extraction_model_configured,
        generate_extraction_text,
    )
    from voiceai.modules.agents.runtime.compiled import CachedAgentReader
    from voiceai.modules.agents.service import AgentService

    # Spec 0012: call-setup reads (definition + prompts, per call) hit the
    # read-through cache; writes invalidate. Unit tests bypass it with fakes.
    # The reader is single-tenant by construction (spec 0020, M1b): its cache
    # entries are keyed by the ambient request tenant, so a lifecycle flip to a
    # shared instance could never serve cross-tenant hits.
    cached = CachedAgentReader(
        definitions=definitions,
        prompt_store=prompt_store,
        tenant_id=current_tenant().tenant_id,
    )
    return AgentService(
        definitions=cached,
        prompt_store=cached,
        extraction_llm=generate_extraction_text,
        require_extraction_model=ensure_extraction_model_configured,
        extraction_system_prompt=EXTRACTION_SYSTEM_PROMPT,
        logger=get_logger("agents"),
        catalog=catalog,
        tools=tools,
    )


def _build_voice_call_service(
    session_store: Any, db_client: Any, environment: Any, tasks: Any, definitions: Any
) -> Any:
    from voiceai.database.constants import Collections
    from voiceai.database.repository import BaseRepository
    from voiceai.modules.voice.adapters.manager import (
        build_assistant_manager,
        record_execution,
    )
    from voiceai.modules.voice.adapters.outbound import OutboundDialBridge
    from voiceai.modules.voice.models import PlacedCall, TalkoPartnerConfig
    from voiceai.modules.voice.repository import VoicePlaceCallRepository
    from voiceai.modules.voice.service import VoiceCallService

    executions: BaseRepository[PlacedCall] = _scoped_collection(db_client, Collections.EXECUTIONS, PlacedCall)
    partners: BaseRepository[TalkoPartnerConfig] = _scoped_collection(
        db_client, Collections.TALKO_PARTNERS, TalkoPartnerConfig
    )
    return VoiceCallService(
        manager_factory=build_assistant_manager,
        execution_recorder=record_execution,
        logger=get_logger("voice"),
        session_store=session_store,
        place_repository=VoicePlaceCallRepository(executions, partners),
        outbound=OutboundDialBridge(tasks=tasks),
        talko_service_base_url=environment.talko_service_base_url,
        definitions=definitions,
        executions_service=_build_executions_service(db_client),
    )


def create_wallet_repository(db_client: Any) -> Any:
    """Build the wallet repository (wallet, ledger, templates) pinned to the ambient tenant.

    Shared by the per-request wallet service and the spec-0048 backfill; like every
    `_scoped_collection` the tenant is read at construction, so call it inside a
    bound tenant, never from a singleton.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `MongoWalletRepository` over the deployment's driver.
    """
    from voiceai.database.constants import Collections
    from voiceai.database.repository import BaseRepository
    from voiceai.modules.wallet.models import LedgerEntry, StoredTemplate, Wallet
    from voiceai.modules.wallet.repository import MongoWalletRepository

    wallet_repo: BaseRepository[Wallet] = _scoped_collection(db_client, Collections.WALLETS, Wallet)
    ledger_repo: BaseRepository[LedgerEntry] = _scoped_collection(db_client, Collections.LEDGER, LedgerEntry)
    template_repo: BaseRepository[StoredTemplate] = _scoped_collection(
        db_client, Collections.AGENT_TEMPLATES, StoredTemplate
    )
    return MongoWalletRepository(wallet_repo, ledger_repo, template_repo)


def _build_wallet_service(db_client: Any) -> Any:
    """Build the wallet service, wiring console-core's balance RPC.

    Phase 5 of the console-core auth/RBAC/wallet migration: unconditional
    as of the Phase D cutover. ``WalletService``'s console path keys its
    lookup on the ambient ``current_tenant().tenant_id`` — a real
    console-core partner_id now that ``ConsoleAuthMiddleware`` is the sole
    identity middleware and binds it that way for every request.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `WalletService` over the tenant-scoped local repository, plus
        console-core's client for balance reads.
    """
    from voiceai.modules.wallet.adapters.console_grpc import get_wallet_service_client
    from voiceai.modules.wallet.service import WalletService

    return WalletService(create_wallet_repository(db_client), get_wallet_service_client())


def _build_numbers_repository(db_client: Any) -> Any:
    """Build the numbers repository over the tenant's scoped view (spec 0074).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `PhoneNumberRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.numbers.models import PhoneNumber
    from voiceai.modules.numbers.repository import PhoneNumberRepository

    return PhoneNumberRepository(_scoped_collection(db_client, Collections.PLATFORM_NUMBERS, PhoneNumber))


def _build_numbers_directory(db_client: Any) -> Any:
    """Build the cross-tenant DID directory for the Talko service routes (spec 0092).

    Deliberately NOT tenant-scoped: the Talko service asks about a number without a tenant. It is only
    reachable behind `TALKO_SERVICE_SECRET` and returns only the routing target.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.modules.numbers.directory import TalkoNumberDirectory
    from voiceai.modules.numbers.models import PhoneNumber
    from voiceai.modules.numbers.repository import PhoneNumberRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    return TalkoNumberDirectory(PhoneNumberRepository(factory(db_client, Collections.PLATFORM_NUMBERS, PhoneNumber)))


def _build_numbers_service(db_client: Any) -> Any:
    """Build the phone numbers service over the tenant's scoped view (spec 0074).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `PhoneNumbersService` bound to the request's tenant.
    """
    from voiceai.modules.numbers.service import PhoneNumbersService

    return PhoneNumbersService(_build_numbers_repository(db_client))


def _build_knowledge_repository(db_client: Any) -> Any:
    """Build the knowledge base repository over the tenant's scoped view (spec 0075).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `KnowledgeBaseRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.knowledge.models import KnowledgeBase
    from voiceai.modules.knowledge.repository import KnowledgeBaseRepository

    return KnowledgeBaseRepository(_scoped_collection(db_client, Collections.PLATFORM_KBS, KnowledgeBase))


def _build_knowledge_service(db_client: Any) -> Any:
    """Build the knowledge base service over the tenant's scoped view (spec 0075).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `KnowledgeService` bound to the request's tenant.
    """
    from voiceai.modules.knowledge.service import KnowledgeService

    return KnowledgeService(_build_knowledge_repository(db_client))


def _build_webhooks_repository(db_client: Any) -> Any:
    """Build the webhooks repository over the tenant's scoped view (spec 0076).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `WebhookRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.webhooks.models import Webhook
    from voiceai.modules.webhooks.repository import WebhookRepository

    return WebhookRepository(_scoped_collection(db_client, Collections.PLATFORM_WEBHOOKS, Webhook))


def _build_webhooks_service(db_client: Any) -> Any:
    """Build the webhooks service over the tenant's scoped view (spec 0076).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `WebhooksService` bound to the request's tenant.
    """
    from voiceai.modules.webhooks.service import WebhooksService

    return WebhooksService(_build_webhooks_repository(db_client))


def _build_integrations_repository(db_client: Any) -> Any:
    """Build the integrations repository over the tenant's scoped view (spec 0077).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        An `IntegrationRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.integrations.models import Integration
    from voiceai.modules.integrations.repository import IntegrationRepository

    return IntegrationRepository(_scoped_collection(db_client, Collections.PLATFORM_INTEGRATIONS, Integration))


def _build_integrations_service(db_client: Any) -> Any:
    """Build the integrations service over the tenant's scoped view (spec 0077).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        An `IntegrationsService` bound to the request's tenant.
    """
    from voiceai.modules.integrations.service import IntegrationsService

    return IntegrationsService(_build_integrations_repository(db_client))


def _build_graph_repository(db_client: Any) -> Any:
    """Build the graph repository over the tenant's scoped view (spec 0078).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `GraphRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.automation.models import GraphDoc, GraphVersion
    from voiceai.modules.automation.repository import GraphRepository

    return GraphRepository(
        _scoped_collection(db_client, Collections.PLATFORM_GRAPHS, GraphDoc),
        _scoped_collection(db_client, Collections.PLATFORM_GRAPH_VERSIONS, GraphVersion),
    )


def _build_graph_service(db_client: Any) -> Any:
    """Build the graph service over the tenant's scoped view (spec 0078).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `GraphService` bound to the request's tenant.
    """
    from voiceai.modules.automation.service import GraphService

    return GraphService(_build_graph_repository(db_client))


def _build_executions_repository(db_client: Any) -> Any:
    """Build the executions repository over the tenant's scoped view (spec 0080).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        An `ExecutionRepository` bound to the request's tenant.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.executions.models import Execution
    from voiceai.modules.executions.repository import ExecutionRepository

    from voiceai.core.db import InMemoryDatabase
    from voiceai.modules.executions.indexes import ExecutionIndexes

    indexes = None if isinstance(db_client, InMemoryDatabase) else ExecutionIndexes(db_client)
    return ExecutionRepository(_scoped_collection(db_client, Collections.PLATFORM_EXECUTIONS, Execution), indexes)


def _build_executions_service(db_client: Any) -> Any:
    """Build the executions service over the tenant's scoped view (spec 0080).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        An `ExecutionsService` bound to the request's tenant.
    """
    from voiceai.modules.executions.service import ExecutionsService

    return ExecutionsService(_build_executions_repository(db_client))


def _build_inbound_store(db_client: Any, platform_store: Any) -> Any:
    """Adapt the numbers module to the voice inbound lookup seam (spec 0047 seam, rewired by 0074).

    The assignment lookup reads the numbers collection **unscoped**, and that is load-bearing:
    an inbound carrier webhook is unauthenticated and arrives before any tenant is known, so
    the DID→agent lookup must see every tenant's numbers. A per-request scoped repository here
    would resolve only the tenant bound at that moment and silently drop the rest of the
    world's inbound calls (spec 0020, M1b).

    The inbound config still comes from the platform store — the `inbound` family retires with
    its own spec.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.modules.numbers.models import PhoneNumber
    from voiceai.modules.numbers.repository import PhoneNumberRepository
    from voiceai.modules.voice.adapters.inbound_store import NumbersInboundStore

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    numbers = PhoneNumberRepository(factory(db_client, Collections.PLATFORM_NUMBERS, PhoneNumber))
    return NumbersInboundStore(numbers, platform_store)


def _build_catalog_service(db_client: Any) -> Any:
    """Build the catalog service over the system-tenant collection view.

    The catalog is platform-global data, so this view binds `SYSTEM_TENANT_ID`
    explicitly — no ambient request tenant is read, which keeps this provider
    safe under any lifecycle (spec 0022, slice 1).
    """
    from voiceai.common.tenancy import SYSTEM_TENANT_ID
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.catalog.models import CatalogEntry
    from voiceai.modules.catalog.repository import CatalogRepository
    from voiceai.modules.catalog.service import CatalogService

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    system_view: Any = TenantScopedRepository(
        factory(db_client, Collections.PROVIDER_CATALOG, CatalogEntry),
        SYSTEM_TENANT_ID,
        Collections.PROVIDER_CATALOG,
    )
    return CatalogService(CatalogRepository(system_view))


def _build_tools_service(db_client: Any, definitions: Any) -> Any:
    """Build the tool registry over system + scoped views (spec 0029, slice 1).

    Also wires a tenant-scoped `VaultRepository` so `create_tool`/`update_tool`
    can resolve a picker-supplied `credential_id` into an `auth_ref` pointer.
    """
    from voiceai.common.tenancy import SYSTEM_TENANT_ID
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.models import IntegrationTemplate, PartnerCredential, PartnerIntegration, ToolDefinition
    from voiceai.modules.tools.repository import ToolsRepository, VaultRepository
    from voiceai.modules.tools.service import ToolsService

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    system: Any = TenantScopedRepository(
        factory(db_client, Collections.TOOLS, ToolDefinition),
        SYSTEM_TENANT_ID,
        Collections.TOOLS,
    )
    scoped: Any = _scoped_collection(db_client, Collections.TOOLS, ToolDefinition)
    vault_views = VaultRepository(
        credentials=_scoped_collection(db_client, Collections.PARTNER_CREDENTIALS, PartnerCredential),
        integrations=_scoped_collection(db_client, Collections.PARTNER_INTEGRATIONS, PartnerIntegration),
        templates=_scoped_collection(db_client, Collections.INTEGRATION_TEMPLATES, IntegrationTemplate),
    )
    link = _AgentToolLinks(definitions=definitions)
    tools = ToolsService(ToolsRepository(system), ToolsRepository(scoped), agent_links=link, credentials=vault_views)
    link.bind(tools)
    return tools


def _build_credential_vault(environment: Any) -> Any:
    """Build the AES-GCM credential vault (spec 0056, Phase-2).

    Singleton-safe: the vault holds only the derived key digest, never a
    tenant, so one process-wide instance serves every request. Empty master
    key fails closed at construction (vault stays dark until configured).

    Args:
        environment: Process configuration carrying `vault_master_key`.

    Returns:
        A `CredentialVault` (or raises `ConfigurationError` when unconfigured).
    """
    from voiceai.modules.tools.vault import CredentialVault

    return CredentialVault(environment.vault_master_key)


def _build_tool_executor(
    db_client: Any,
    cache_client: Any,
    environment: Any,
    vault: Any,
    agent_definitions: Any,
    tools_service: Any,
    orchestration_service: Any,
) -> Any:
    """Build the tenant-scoped tool executor (spec 0056, Phase-1; spec 0059 store).

    Called per request (Factory): the tenant binds at construction through
    the scoped tools/logs/vault views, so a Singleton must never serve this
    (first-request pinning). The `tools_execute_enabled` flag gates at the
    chat/voice seam (callers check before invoking), not here.

    Also wires this request's `SubAgentRunner` (Feature 5) via
    `container_orchestration.wire_sub_agent_runner` (kept in its own file —
    see that module's docstring).
    """
    from voiceai.common.tenancy import current_tenant
    from voiceai.core.container_orchestration import wire_sub_agent_runner
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.auth_resolver import ToolAuthResolver
    from voiceai.modules.tools.credential_store import VaultCredentialStore
    from voiceai.modules.tools.executor import ToolExecutor
    from voiceai.modules.tools.models import (
        IntegrationTemplate,
        PartnerCredential,
        PartnerIntegration,
        ToolDefinition,
        ToolExecutionLog,
    )
    from voiceai.modules.tools.repository import LogsRepository, ToolsRepository, VaultRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    tenant_id = current_tenant().tenant_id
    tools_view: Any = TenantScopedRepository(
        factory(db_client, Collections.TOOLS, ToolDefinition),
        tenant_id,
        Collections.TOOLS,
    )
    logs_view: Any = TenantScopedRepository(
        factory(db_client, Collections.TOOL_EXECUTION_LOGS, ToolExecutionLog),
        tenant_id,
        Collections.TOOL_EXECUTION_LOGS,
    )
    vault_views = VaultRepository(
        credentials=TenantScopedRepository(
            factory(db_client, Collections.PARTNER_CREDENTIALS, PartnerCredential),
            tenant_id,
            Collections.PARTNER_CREDENTIALS,
        ),
        integrations=TenantScopedRepository(
            factory(db_client, Collections.PARTNER_INTEGRATIONS, PartnerIntegration),
            tenant_id,
            Collections.PARTNER_INTEGRATIONS,
        ),
        templates=TenantScopedRepository(
            factory(db_client, Collections.INTEGRATION_TEMPLATES, IntegrationTemplate),
            tenant_id,
            Collections.INTEGRATION_TEMPLATES,
        ),
    )
    auth = ToolAuthResolver(redis_cache=cache_client, credential_store=VaultCredentialStore(vault_views, vault))
    executor = ToolExecutor(ToolsRepository(tools_view), LogsRepository(logs_view), auth)
    wire_sub_agent_runner(executor, tenant_id, agent_definitions, tools_service, orchestration_service)
    return executor


def _vault_views_for(db_client: Any, tenant_id: str) -> Any:
    """Compose the three vault collections under one explicit tenant view.

    Hoisted so both the per-request integration service (ambient tenant)
    and the login sync port (state-record tenant) build identical views —
    the anonymous callback cannot use ambient binding (middleware binds
    SYSTEM there), so the port passes the tenant explicitly instead.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        tenant_id: Owner tenant for the three scoped views.

    Returns:
        A `VaultRepository` bound to `tenant_id`.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.models import IntegrationTemplate, PartnerCredential, PartnerIntegration
    from voiceai.modules.tools.repository import VaultRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    return VaultRepository(
        credentials=TenantScopedRepository(
            factory(db_client, Collections.PARTNER_CREDENTIALS, PartnerCredential),
            tenant_id,
            Collections.PARTNER_CREDENTIALS,
        ),
        integrations=TenantScopedRepository(
            factory(db_client, Collections.PARTNER_INTEGRATIONS, PartnerIntegration),
            tenant_id,
            Collections.PARTNER_INTEGRATIONS,
        ),
        templates=TenantScopedRepository(
            factory(db_client, Collections.INTEGRATION_TEMPLATES, IntegrationTemplate),
            tenant_id,
            Collections.INTEGRATION_TEMPLATES,
        ),
    )


def _policy_repo_for(db_client: Any, tenant_id: str) -> Any:
    """Build the org-policy view for one explicit tenant (spec 0081, P2).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        tenant_id: Owner tenant for the scoped policy view.

    Returns:
        An `OrgPolicyRepository` bound to `tenant_id`.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.models import OrgPolicy
    from voiceai.modules.tools.org_policy_repository import OrgPolicyRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    return OrgPolicyRepository(
        TenantScopedRepository(
            factory(db_client, Collections.INTEGRATION_ORG_POLICIES, OrgPolicy),
            tenant_id,
            Collections.INTEGRATION_ORG_POLICIES,
        )
    )


def _audit_repo_for(db_client: Any, tenant_id: str) -> Any:
    """Build the governance-audit view for one explicit tenant (spec 0081, P2).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        tenant_id: Owner tenant for the scoped audit view.

    Returns:
        An `AuditRepository` bound to `tenant_id`.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.audit_repository import AuditRepository
    from voiceai.modules.tools.models import IntegrationAuditLog

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    return AuditRepository(
        TenantScopedRepository(
            factory(db_client, Collections.INTEGRATION_AUDIT_LOG, IntegrationAuditLog),
            tenant_id,
            Collections.INTEGRATION_AUDIT_LOG,
        )
    )


def _tools_repo_for(db_client: Any, tenant_id: str) -> Any:
    """Build the tool registry view for one explicit tenant.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        tenant_id: Owner tenant for the scoped tools view.

    Returns:
        A `ToolsRepository` bound to `tenant_id`.
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.models import ToolDefinition
    from voiceai.modules.tools.repository import ToolsRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    return ToolsRepository(
        TenantScopedRepository(
            factory(db_client, Collections.TOOLS, ToolDefinition),
            tenant_id,
            Collections.TOOLS,
        )
    )


def _sync_tools_for(db_client: Any, vault: Any) -> Any:
    """Port: sync one provider's tools under an explicit tenant.

    The OAuth callback runs anonymous (SYSTEM ambient), but the credential
    it just sealed belongs to the state record's tenant — so the sync it
    triggers cannot use the per-request service (ambient-bound). This port
    builds an identical service bound to the given tenant instead. `dcr`
    stays `None`: sync never registers.

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        vault: The process `CredentialVault` (envelope encryption).

    Returns:
        An async `(tenant_id, provider) -> sync counters` callable.
    """
    from voiceai.common.tenancy import SYSTEM_TENANT_ID
    from voiceai.modules.tools.integration_service import IntegrationService

    async def run(tenant_id: str, provider: str) -> dict[str, Any]:
        service = IntegrationService(
            system=_vault_views_for(db_client, SYSTEM_TENANT_ID),
            tenant=_vault_views_for(db_client, tenant_id),
            vault=vault,
            dcr=None,
            tools=_tools_repo_for(db_client, tenant_id),
        )
        return await service.sync_tools(provider)

    return run


def _build_integration_service(db_client: Any, vault: Any, environment: Any) -> Any:
    """Build the vault-state service over system + tenant views (spec 0058).

    Called per request (Factory): the tenant binds at construction through
    the scoped vault views, so a Singleton must never serve this
    (first-request pinning). The vault itself is tenant-free (Singleton).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        vault: The process `CredentialVault` (envelope encryption).
        environment: Process configuration (`public_base_url` pins the
            callback URL sent as RFC 7591 `redirect_uris` at DCR; empty
            keeps the old registration body).

    Returns:
        An `IntegrationService` with a stateless `DcrService` attached.
    """
    from voiceai.common.tenancy import SYSTEM_TENANT_ID, current_tenant
    from voiceai.modules.tools.dcr_service import DcrService
    from voiceai.modules.tools.integration_service import IntegrationService

    from voiceai.common.constants import API_PREFIX
    from voiceai.modules.tools import constants as tools_constants

    base_url = str(getattr(environment, "public_base_url", "") or "").rstrip("/")
    redirect_uris = [f"{base_url}{API_PREFIX}{tools_constants.OAUTH_CALLBACK_PATH}"] if base_url else None

    return IntegrationService(
        system=_vault_views_for(db_client, SYSTEM_TENANT_ID),
        tenant=_vault_views_for(db_client, current_tenant().tenant_id),
        vault=vault,
        dcr=DcrService(redirect_uris=redirect_uris),
        tools=_tools_repo_for(db_client, current_tenant().tenant_id),
        policies=_policy_repo_for(db_client, current_tenant().tenant_id),
        audit=_audit_repo_for(db_client, current_tenant().tenant_id),
    )


def _build_oauth_service(db_client: Any, vault: Any, cache_client: Any, environment: Any) -> Any:
    """Build the OAuth2 login service over a tenant-view factory (spec 0061).

    Called per request (Factory), but the callback route is anonymous: the
    service resolves vault views per state-record tenant through `repos_for`,
    so no ambient binding is read at construction (first-request pinning is
    impossible — views materialize per call).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        vault: The process `CredentialVault` (token sealing).
        cache_client: Redis state backend, or `None` (login stays dark).
        environment: Process configuration (`public_base_url` pins callback).

    Returns:
        An `OAuthService` (Redis `None` fails closed per call, not here).
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.tools.models import IntegrationTemplate, PartnerCredential, PartnerIntegration
    from voiceai.modules.tools.oauth_service import OAuthService
    from voiceai.modules.tools.repository import VaultRepository

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository

    def _views(tenant_id: str) -> VaultRepository:
        return VaultRepository(
            credentials=TenantScopedRepository(
                factory(db_client, Collections.PARTNER_CREDENTIALS, PartnerCredential),
                tenant_id,
                Collections.PARTNER_CREDENTIALS,
            ),
            integrations=TenantScopedRepository(
                factory(db_client, Collections.PARTNER_INTEGRATIONS, PartnerIntegration),
                tenant_id,
                Collections.PARTNER_INTEGRATIONS,
            ),
            templates=TenantScopedRepository(
                factory(db_client, Collections.INTEGRATION_TEMPLATES, IntegrationTemplate),
                tenant_id,
                Collections.INTEGRATION_TEMPLATES,
            ),
        )

    return OAuthService(
        repos_for=_views,
        vault=vault,
        redis=cache_client,
        public_base_url=environment.public_base_url,
        sync_tools_for=_sync_tools_for(db_client, vault),
    )


def _build_privacy_service(db_client: Any) -> Any:
    """Build the privacy service over a tenant-scoped consent view (spec 0071).

    Called per request (Factory): the scoped view pins the ambient tenant at
    construction, so a Singleton must never serve this (first-request pinning).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).

    Returns:
        A `PrivacyService` over this request's consent view.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.privacy.models import ConsentRecord, PrivacyAuditRecord
    from voiceai.modules.privacy.repository import ConsentRepository, PrivacyAuditRepository
    from voiceai.modules.privacy.service import PrivacyService

    return PrivacyService(
        ConsentRepository(_scoped_collection(db_client, Collections.CONSENT_RECORDS, ConsentRecord)),
        PrivacyAuditRepository(_scoped_collection(db_client, Collections.PRIVACY_AUDIT_LOG, PrivacyAuditRecord)),
    )


def _build_retention_service(db_client: Any, environment: Any) -> Any:
    """Build the retention service with env-TTLd purge targets (spec 0073).

    System-wide by construction: retention is a platform duty, not a tenant's,
    so the targets walk the *unscoped* repositories and never read the ambient
    tenant. That is what makes this provider a `Singleton` — a
    `_scoped_collection` here would pin the first request's tenant forever
    (spec 0020, M1b). A test pins that the registry omits `CONSENT_RECORDS`:
    consent is a legal record and is never retention-purged (spec 0071).

    Args:
        db_client: `InMemoryDatabase` (tests/dev) or `MotorDatabase` (Atlas).
        environment: Process configuration (per-collection TTLs).

    Returns:
        A `RetentionService`.
    """
    from datetime import datetime, timedelta

    from voiceai.common.datetime_utils import UTC
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository, walk_pages
    from voiceai.modules.chat.models import ChatSession
    from voiceai.modules.privacy.models import PrivacyAuditRecord
    from voiceai.modules.privacy.retention import RetentionService
    from voiceai.modules.tools.models import ToolExecutionLog

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository

    def _expired(updated_at: datetime, threshold: datetime) -> bool:
        """Report whether `updated_at` predates `threshold`; naive reads are UTC."""
        aware = updated_at.replace(tzinfo=UTC) if updated_at.tzinfo is None else updated_at
        return aware < threshold

    def _target(collection: Any, model: Any, ttl_s: int) -> tuple[int, Any]:
        """Register one collection: build its repository once, return (ttl, erase)."""
        repo = factory(db_client, collection, model)

        async def _erase(cutoff: datetime) -> int:
            """Soft-erase every active row whose last write predates the TTL."""
            threshold = cutoff - timedelta(seconds=ttl_s)
            erased = 0
            async for row in walk_pages(repo):
                if _expired(row.updated_at, threshold) and await repo.soft_delete(row.id or ""):
                    erased += 1
            return erased

        return ttl_s, _erase

    return RetentionService(
        {
            "privacy_audit_log": _target(
                Collections.PRIVACY_AUDIT_LOG, PrivacyAuditRecord, environment.retention_privacy_audit_s
            ),
            "chat_sessions": _target(Collections.CHAT_SESSIONS, ChatSession, environment.retention_chat_sessions_s),
            "tool_execution_logs": _target(
                Collections.TOOL_EXECUTION_LOGS, ToolExecutionLog, environment.retention_tool_execution_logs_s
            ),
        }
    )


def _build_mcp_server_router(tools_service: Any, tool_executor: Any) -> Any:
    """Build the MCP server envelope router over tenant-wired services (spec 0057).

    Called per request (Factory): both services already carry this request's
    tenant views, so the router inherits tenancy without reading it (the one
    `tenant_id` read below serves the executor's audit stamp only). Pilot
    allowlist = tenant-visible non-deprecated non-`internal` rows (registry
    visibility, NOT per-agent refs — pinned in the tools `CONTRACT.md`).

    Args:
        tools_service: The request's `ToolsService` (system+tenant reads).
        tool_executor: The request's `ToolExecutor` (guarded execution+audit).

    Returns:
        A `McpServerRouter` serving this tenant's visible tools.
    """
    from voiceai.common.tenancy import current_tenant
    from voiceai.modules.tools.adapters.mcp.server import KeySnapshot, McpServerRouter
    from voiceai.modules.tools.constants import TOOL_KIND_INTERNAL

    async def _visible() -> list[dict[str, Any]]:
        rows = await tools_service.list_tools()
        return [
            {"name": row.tool_id, "description": row.description, "inputSchema": row.parameters}
            for row in rows
            if not row.deprecated and row.kind != TOOL_KIND_INTERNAL
        ]

    async def _call(name: str, arguments: dict[str, Any]) -> Any:
        visible = await _visible()
        refs = [str(item["name"]) for item in visible]
        tenant_id = current_tenant().tenant_id
        outcome = await tool_executor.execute_tool(
            tool_id=name,
            arguments=arguments,
            agent_snapshot=KeySnapshot(agent_id=f"mcp:{tenant_id}", tool_refs=refs),
            tenant=tenant_id,
        )
        return {"success": outcome.success, "summary": outcome.result_summary, "result": outcome.data}

    return McpServerRouter(list_tools=_visible, call_tool=_call)


class _AgentToolLinks:
    """AgentToolLink over the scoped definitions port (spec 0046 integrator).

    Structural conformance only — never imports the tools Protocol
    (`LlmPort` precedent). Both this link and the definitions port are built
    per request under the same ambient tenant, so the cascade is same-tenant
    by construction; the tools service stays the only writer-facing surface.

    The re-materialize call reuses `AgentService._resolve_tool_refs` through
    an uninitialized instance carrying only `_tools`/`_logger`: that chain is
    verified `_tools`/`_logger`-only (no catalog/definitions/prompts reads),
    and `tests/arch/test_tool_livelink.py` pins the seam — any future chain
    drift fails there loudly instead of AttributeError-ing here.
    """

    def __init__(self, definitions: Any) -> None:
        """Bind the scoped definitions port; `bind` attaches the tools service.

        Args:
            definitions: Tenant-scoped agent definitions port (raw dict seam).
        """
        from voiceai.modules.agents.service import AgentService

        self._definitions = definitions
        self._service: AgentService | None = None

    def bind(self, tools: Any) -> None:
        """Attach the tools service whose rows the cascade re-resolves.

        Two-step construction because the tools service takes this link in
        its own ctor: build link → build service with `agent_links=link` →
        bind. Unbound links count/rematerialize nothing (warn-and-zero, same
        posture as `agent_links=None`).

        Args:
            tools: The `ToolsService` under construction (ref resolution reads).
        """
        from voiceai.modules.agents.service import AgentService

        service = AgentService.__new__(AgentService)
        service._tools = tools
        service._logger = get_logger("agents")
        self._service = service

    async def _referencing_dumps(self, tool_id: str) -> list[tuple[str, dict[str, Any]]]:
        """Return `(agent_id, config)` pairs attaching `tool_id` in this tenant.

        Args:
            tool_id: The `{kind}:{name}` natural key.

        Returns:
            Attached agent configs (raw `data` dicts, never persisted here).
        """
        from voiceai.modules.agents.service import AgentService

        found: list[tuple[str, int, dict[str, Any]]] = []
        for position, record in enumerate(await self._definitions.list_agents()):
            if not isinstance(record, dict):
                continue
            config = record.get("data")
            if not isinstance(config, dict):
                continue
            refs: list[str] = []
            for block in AgentService._api_tools_blocks(config):
                refs.extend(AgentService._attached_refs(block))
            if tool_id in refs:
                agent_id = record.get("agent_id")
                if isinstance(agent_id, str) and agent_id:
                    found.append((agent_id, position, config))
        found.sort(key=lambda item: item[1])
        return [(agent_id, config) for agent_id, _, config in found]

    async def count_referencing_agents(self, tool_id: str) -> int:
        """Count this tenant's agents attaching `tool_id` (exact)."""
        return len(await self._referencing_dumps(tool_id))

    async def rematerialize_tool(self, tool_id: str, *, limit: int) -> int:
        """Re-materialize at most `limit` attached agents, persisting clean ones.

        Per-agent isolation (AGENTS.md section 5): one bad dump logs and the
        loop continues; `asyncio.CancelledError` is never swallowed.

        Args:
            tool_id: The `{kind}:{name}` natural key.
            limit: Max agents processed per call (Slice A fan-out bound).

        Returns:
            The count persisted without problems (0 when unbound).
        """
        import asyncio

        service = self._service
        if service is None:
            get_logger("tools").warning("livelink cascade skipped: agent link unbound")
            return 0
        tool_logger = get_logger("tools")
        propagated = 0
        for agent_id, config in await self._referencing_dumps(tool_id):
            if propagated >= limit:
                break
            try:
                problems = await service.rematerialize_agent_tools(config)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad dump must not fail the write
                tool_logger.warning("livelink rematerialize failed for agent %s: %s", agent_id, type(exc).__name__)
                continue
            if problems:
                tool_logger.warning("livelink rematerialize skipped for agent %s: %s", agent_id, "; ".join(problems))
                continue
            await self._definitions.save_agent(agent_id, config)
            propagated += 1
        return propagated


def _build_chat_service(
    db_client: Any, definitions: Any, tools_service: Any, tool_executor: Any, orchestration_service: Any, environment: Any
) -> Any:
    """Build the chat service over a scoped sessions view (spec 0038, Phase D).

    Tool execution goes through the same per-request `tool_executor` the
    tools module's MCP route uses — never a chat-local shortcut.

    `orchestration_service`/`environment.orchestration_enabled` wire
    Feature 5's two-gate delegation check (see
    `chat/service.py::ChatOrchestrationPort`); neither gate being open
    costs this a no-op per-turn read.
    """
    from voiceai.database.constants import Collections
    from voiceai.modules.chat.adapters.llm import stream_chat_turn
    from voiceai.modules.chat.adapters.tools import ChatToolsCatalog
    from voiceai.modules.chat.models import ChatSession
    from voiceai.modules.chat.repository import ChatSessionsRepository
    from voiceai.modules.chat.service import ChatService

    scoped = _scoped_collection(db_client, Collections.CHAT_SESSIONS, ChatSession)
    return ChatService(
        repository=ChatSessionsRepository(scoped),
        definitions=definitions,
        stream=stream_chat_turn,
        tools_catalog=ChatToolsCatalog(tools_service),
        tool_executor=tool_executor,
        orchestration=orchestration_service,
        orchestration_enabled=environment.orchestration_enabled,
    )


def _build_voices_service(db_client: Any, definitions: Any, catalog: Any) -> Any:
    """Build the voice-library service over the ambient tenant's view.

    Called per request (Factory): the tenant binds at construction, so a
    Singleton must never serve this (first-request pinning). Agent attach and
    provider names resolve through the injected ports (spec 0025).
    """
    from voiceai.core.db import InMemoryDatabase
    from voiceai.database.constants import Collections
    from voiceai.database.repository import InMemoryRepository, MotorRepository
    from voiceai.database.scoped import TenantScopedRepository
    from voiceai.modules.voices.models import VoiceRecord
    from voiceai.modules.voices.repository import VoicesRepository
    from voiceai.modules.voices.service import VoicesService

    factory = InMemoryRepository if isinstance(db_client, InMemoryDatabase) else MotorRepository
    current = current_tenant().tenant_id
    scoped: Any = TenantScopedRepository(
        factory(db_client, Collections.VOICES, VoiceRecord), current, Collections.VOICES
    )
    return VoicesService(VoicesRepository(scoped), definitions=definitions, catalog=catalog)


class VoiceAIContainer(containers.DeclarativeContainer):
    """The central dependency injection container for VoiceAI."""

    # Core Infrastructure
    environment = providers.Singleton(get_environment)

    redis_client = providers.Singleton(create_redis, environment)
    redis_cache = providers.Singleton(create_redis_cache, environment)
    db_client = providers.Singleton(create_db, environment)

    # Process task lifecycle (AGENTS.md §5): retained background work cancels here.
    task_registry = providers.Singleton(TaskRegistry)

    auth_store = providers.Singleton(create_auth_store, db_client, redis_cache)
    # Spec 0048: the frozen platform routers persist through the greenfield repositories.
    platform_store = providers.Singleton(create_platform_store, db_client, auth_store)
    # Spec 0047 seam: the inbound webhook resolves called numbers through the same store.
    inbound_store = providers.Factory(_build_inbound_store, db_client, platform_store)

    # Auth Module
    auth_service = providers.Factory(_build_auth_service, auth_store, environment)
    token_service = providers.Singleton(_build_token_service, auth_store, environment)
    user_repo = providers.Factory(_build_user_repo, auth_store)

    # Tenancy (spec 0020, M1b): ConsoleAuthMiddleware resolves callers through
    # this, never by importing a module — the container is the single
    # composition point.
    console_identity_resolver = providers.Factory(_build_console_identity_resolver, redis_cache, auth_service, environment)

    # Health Module: readiness probes the Redis the app uses — the cache client, the
    # same singleton the auth store holds (spec 0053). `redis_client` above is the
    # legacy single-URL alias with no production consumer; never wire it here again.
    health_repository = providers.Factory(_build_health_repository, cache_client=redis_cache, db_client=db_client)
    health_service = providers.Factory(
        _build_health_service,
        repo=health_repository,
        logger=providers.Callable(get_logger, "health"),
        started_at=providers.Callable(utc_now),
    )

    # Catalog Module: system-tenant rows, no ambient read — Singleton is safe.
    catalog_service = providers.Singleton(_build_catalog_service, db_client)

    # Agents Module: per-request collection views (spec 0020, M1b). These must
    # stay Factory, never Singleton: a shared instance would pin the first
    # request's tenant on every later request. The driver handles underneath
    # are stateless, so per-request views cost an object allocation, not a socket.
    agent_definitions = providers.Factory(_build_agent_definitions, db_client)
    agent_session_store = providers.Factory(_build_agent_prompt_store, db_client)

    # Tools Module providers live here (below agents): the agent service
    # resolves shared tool refs through the tools service, and the tools
    # service cascades edits back through the agent link (spec 0046) — the
    # link closes over the scoped definitions above, same ambient tenant.
    tools_service = providers.Factory(_build_tools_service, db_client, agent_definitions)

    # Feature 5: declared before tool_executor so one instance threads into
    # both the executor's SubAgentRunner and chat_service below.
    orchestration_service = providers.Factory(build_orchestration_service, db_client, agent_definitions)

    # Spec 0056 execution lane: vault is tenant-free (Singleton safe), the
    # executor is per-request (Factory — same pinning hazard as tools_service).
    credential_vault = providers.Singleton(_build_credential_vault, environment)
    tool_executor = providers.Factory(
        _build_tool_executor,
        db_client,
        redis_cache,
        environment,
        credential_vault,
        agent_definitions,
        tools_service,
        orchestration_service,
    )
    integration_service = providers.Factory(_build_integration_service, db_client, credential_vault, environment)
    oauth_service = providers.Factory(_build_oauth_service, db_client, credential_vault, redis_cache, environment)
    mcp_server_router = providers.Factory(_build_mcp_server_router, tools_service, tool_executor)

    # Spec 0071 privacy lane: per-request (Factory — the scoped consent view
    # pins the ambient tenant at construction, same hazard as tools_service).
    privacy_service = providers.Factory(_build_privacy_service, db_client)
    retention_service = providers.Singleton(_build_retention_service, db_client, environment)

    agent_service = providers.Factory(
        _build_agent_service,
        definitions=agent_definitions,
        prompt_store=agent_session_store,
        catalog=catalog_service,
        tools=tools_service,
    )

    # Chat/lead_lists/widget: per-request tenant views (Factory, never
    # Singleton — same pinning hazard as every other scoped view above).
    chat_service = providers.Factory(
        _build_chat_service, db_client, agent_definitions, tools_service, tool_executor, orchestration_service, environment
    )
    lead_lists_service = providers.Factory(build_lead_lists_service, db_client)
    campaigns_service = providers.Factory(build_campaigns_service, environment, db_client, auth_store)
    widget_service = providers.Factory(build_widget_service, db_client, agent_definitions)

    # Voice Module
    voice_call_service = providers.Factory(
        _build_voice_call_service,
        session_store=agent_session_store,
        db_client=db_client,
        environment=environment,
        tasks=task_registry,
        definitions=agent_definitions,
    )

    # Wallet Module
    wallet_service = providers.Factory(_build_wallet_service, db_client=db_client)

    # Voices Module: per-request tenant view (spec 0025). Factory, never
    # Singleton — same pinning hazard as the other scoped views.
    voices_service = providers.Factory(_build_voices_service, db_client, agent_definitions, catalog_service)

    # Numbers module (spec 0074): per-request tenant view, like every scoped
    # service — Factory, never Singleton (a singleton would pin the first
    # request's tenant).
    numbers_service = providers.Factory(_build_numbers_service, db_client=db_client)
    numbers_directory = providers.Factory(_build_numbers_directory, db_client=db_client)

    # Knowledge module (spec 0075): per-request tenant view, like every scoped service.
    knowledge_service = providers.Factory(_build_knowledge_service, db_client=db_client)

    # Webhooks module (spec 0076): per-request tenant view, like every scoped service.
    webhooks_service = providers.Factory(_build_webhooks_service, db_client=db_client)

    # Integrations module (spec 0077): per-request tenant view, like every
    # scoped service. Holds credentials; the service is what masks them.
    integrations_service = providers.Factory(_build_integrations_service, db_client=db_client)

    # Automation module (spec 0078): per-request tenant view. Carries the graph
    # engine as well as the records — they move as one unit by design.
    graph_service = providers.Factory(_build_graph_service, db_client=db_client)

    # Executions module (spec 0080): per-request tenant view. Holds call
    # records and the simulated-call runner the workflow engine calls.
    executions_service = providers.Factory(_build_executions_service, db_client=db_client)


async def aclose_container(container: VoiceAIContainer) -> None:
    """Release the container's infrastructure clients and background work.

    Dependency-injector drops methods defined on declarative containers, so shutdown
    lives here, not on the class. All providers are resolved unconditionally: client
    construction opens no socket (documented, tested), so closing an unused container
    is a safe no-op, and the current binding — override or built — is always released.
    One client's close failure never blocks the others.

    Args:
        container: The container whose clients to release.
    """
    await _close_client(container.redis_client())
    await _close_client(container.redis_cache())
    await _close_client(container.db_client())
    await _close_client(container.task_registry())


def build_container(env: Environment | None = None) -> VoiceAIContainer:
    """Compose the process: configuration, logging, infrastructure clients.

    Args:
        env: Explicit configuration; `None` uses the cached process environment.

    Returns:
        A wired container.
    """
    environment = env if env is not None else get_environment()
    configure_logging(environment.log_level)

    container = VoiceAIContainer()
    container.environment.override(providers.Singleton(lambda: environment))

    summary = environment.model_dump(exclude=_SENSITIVE_ENV_FIELDS)
    get_logger(_LOGGER_MODULE).info(_LOG_CONTAINER_BUILT, redact_secrets(summary))

    container.wire(
        modules=[
            "voiceai.modules.auth.controller",
            "voiceai.modules.catalog.controller",
            "voiceai.modules.chat.controller",
            "voiceai.modules.tools.controller",
            "voiceai.modules.voices.controller",
            "voiceai.modules.health.controller",
            "voiceai.modules.agents.controller",
            "voiceai.modules.voice.controller",
            "voiceai.modules.wallet.controller",
            "voiceai.modules.privacy.controller",
            "voiceai.modules.numbers.controller",
            "voiceai.modules.knowledge.controller",
            "voiceai.modules.webhooks.controller",
            "voiceai.modules.integrations.controller",
            "voiceai.modules.automation.controller",
            "voiceai.modules.executions.controller",
            "voiceai.modules.lead_lists.controller",
            "voiceai.modules.campaigns.controller",
            "voiceai.modules.widget.controller",
            "voiceai.modules.orchestration.controller",
        ]
    )

    return container
