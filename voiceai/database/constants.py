"""Single registry of persistence literals: collection names and repository messages."""

from __future__ import annotations

from enum import Enum
from typing import Final


class Collections(str, Enum):
    """Canonical collection/table name for every persisted model (AGENTS.md rule 5).

    A repository that spells a collection name inline instead of taking a member of this
    enum is a violation: renaming a collection must be a one-line change here.
    """

    USERS = "users"
    AGENTS = "agents"
    EXECUTIONS = "executions"
    HEALTH_CHECKS = "health_checks"
    WALLETS = "wallets"
    LEDGER = "ledger"
    TALKO_PARTNERS = "talko_partners"
    #: Seed agent-template catalog (T5b: templates.py is the seed source).
    AGENT_TEMPLATES = "agent_templates"
    #: Auth collections (greenfield T0 registry; stores land in the auth turn T2).
    #: Sessions-refresh holds opaque rotating refresh tokens (TTL on `expires_at`);
    #: revoked-tokens holds access-token denylist entries (TTL = access TTL).
    SESSIONS = "sessions"
    INVITES = "invites"
    AUTH_EVENTS = "auth_events"
    API_KEYS = "api_keys"
    REVOKED_TOKENS = "revoked_tokens"
    #: Agent prompt blobs (greenfield T3 replaces CWD-relative `agent_data/` files).
    AGENT_PROMPTS = "agent_prompts"
    #: Provider catalog rows (spec 0022, M-catalog): system-tenant modality /
    #: provider / model documents the agent builder dropdowns read.
    PROVIDER_CATALOG = "provider_catalog"
    #: Custom voice library rows (spec 0025, M-voices): tenant-scoped
    #: per-agent voices.
    VOICES = "voices"
    #: Shareable tool rows (spec 0029, Phase B): system internal tools +
    #: tenant tools and webhooks.
    TOOLS = "tools"
    #: Per-agent chat sessions (spec 0038, Phase C): tenant-scoped
    #: text-conversation histories.
    CHAT_SESSIONS = "chat_sessions"
    #: Identity program rows (spec 0040, Phase D): tenants, organizations,
    #: teams, memberships. Always written stamped; backfill asserts.
    TENANTS = "tenants"
    ORGANIZATIONS = "organizations"
    TEAMS = "teams"
    MEMBERSHIPS = "memberships"
    #: Legacy platform bridge (spec 0048, Slice A): the frozen `platform/router.py`
    #: families persisted verbatim (payload under a tenant-stamped envelope) until
    #: M6 migrates each into its module. Namespaced so they never collide with a
    #: module collection (`executions` already holds `PlacedCall`).
    PLATFORM_EXECUTIONS = "platform_executions"
    PLATFORM_BATCHES = "platform_batches"
    #: The numbers family. Owned by `voiceai/modules/numbers` since spec 0074 —
    #: the name is deliberately unchanged so live rows are not orphaned by a
    #: rename, which is why the member keeps its `PLATFORM_` prefix.
    PLATFORM_NUMBERS = "platform_numbers"
    #: The knowledge bases family. Owned by `voiceai/modules/knowledge` since
    #: spec 0075 — the name predates the module and renaming it would orphan
    #: live rows, which is why the member keeps its `PLATFORM_` prefix.
    PLATFORM_KBS = "platform_kbs"
    PLATFORM_TOOLS = "platform_tools"
    PLATFORM_WEBHOOKS = "platform_webhooks"
    PLATFORM_INBOUND = "platform_inbound"
    PLATFORM_VOICES = "platform_voices"
    PLATFORM_VECTOR = "platform_vector"
    PLATFORM_SUBACCOUNTS = "platform_subaccounts"
    PLATFORM_INTEGRATIONS = "platform_integrations"
    PLATFORM_GRAPHS = "platform_graphs"
    PLATFORM_GRAPH_VERSIONS = "platform_graph_versions"
    PLATFORM_WORKFLOWS = "platform_workflows"
    PLATFORM_WORKFLOW_VERSIONS = "platform_workflow_versions"
    PLATFORM_WORKFLOW_RUNS = "platform_workflow_runs"
    PLATFORM_WORKFLOW_CAMPAIGNS = "platform_workflow_campaigns"
    PLATFORM_LEDGER = "platform_ledger"
    PLATFORM_SINGLETONS = "platform_singletons"
    #: Tool execution + vault state (spec 0056, Phase-2): execution logs plus the
    #: AES-GCM credential/integration rows. New collections, no migration.
    TOOL_EXECUTION_LOGS = "tool_execution_logs"
    PARTNER_CREDENTIALS = "partner_credentials"
    PARTNER_INTEGRATIONS = "partner_integrations"
    INTEGRATION_TEMPLATES = "integration_templates"
    #: Enterprise sharing rulebook + governance trail (spec 0081, Phase-1):
    #: one OrgPolicy row per org, one append-only row per governance decision.
    #: New collections, no migration — readers tolerate their absence.
    INTEGRATION_ORG_POLICIES = "integration_org_policies"
    INTEGRATION_AUDIT_LOG = "integration_audit_log"
    #: GDPR consent records (spec 0071): demonstrable consent per subject/purpose.
    #: Grants and withdrawals both persist; withdrawal is a tombstone, never a delete.
    CONSENT_RECORDS = "consent_records"
    #: GDPR privacy audit trail (spec 0072): one row per subject-rights action
    #: (access/rectification/erasure), so the act itself is provable.
    PRIVACY_AUDIT_LOG = "privacy_audit_log"
    #: Campaign lead lists (lead_lists module): one row per uploaded list, plus
    #: one row per lead. New collections, no migration.
    LEAD_LISTS = "lead_lists"
    CAMPAIGN_LEADS = "campaign_leads"
    #: Campaigns v2 (campaigns module, spec 0084): campaigns, per-recipient rows,
    #: dial attempts, append-only audit events and resumable upload sessions.
    CAMPAIGNS = "campaigns"
    CAMPAIGN_RECIPIENTS = "campaign_recipients"
    CAMPAIGN_ATTEMPTS = "campaign_attempts"
    CAMPAIGN_EVENTS = "campaign_events"
    CAMPAIGN_UPLOADS = "campaign_uploads"
    #: Per (campaign, shard) status counters `$inc`-ed on every recipient transition (no hot document).
    CAMPAIGN_COUNTERS = "campaign_counters"
    #: Calls placed per (campaign, local day) for the daily call cap; one small row per campaign per day.
    CAMPAIGN_DAILY_COUNTS = "campaign_daily_counts"
    #: Per-tenant do-not-call numbers for campaigns (unique per tenant + phone).
    DNC_ENTRIES = "dnc_entries"
    #: One row per agent with an embeddable widget enabled (widget module,
    #: spec 0038 Phase D follow-on). New collection, no migration.
    AGENT_WIDGET_SECRETS = "agent_widget_secrets"
    #: Multi-agent orchestration (orchestration module, Feature 5): one row
    #: per declared parent->child delegation route, plus an audit-only log
    #: of each delegation actually run. New collections, no migration.
    AGENT_ROUTES = "agent_routes"
    AGENT_INVOCATION_LOGS = "agent_invocation_logs"


# Repository error text and the detail keys attached to it. Messages stay generic on purpose:
# they travel to clients inside the error envelope (AGENTS.md §4, error opacity).
DOCUMENT_NOT_FOUND_MESSAGE: Final[str] = "Document not found"
DETAIL_COLLECTION: Final[str] = "collection"
DETAIL_ITEM_ID: Final[str] = "item_id"

#: Document field carrying the isolation boundary (spec 0020, M1b). Scoped
#: repositories and the backfill reference the field through this, never a literal.
TENANT_ID_FIELD: Final[str] = "tenant_id"

# Mongo driver timeouts (spec 0003): every operation is bounded (AGENTS.md §4 — a hung
# database must degrade, never wedge a loop). Wired at client construction so they cover
# all operations without per-call kwargs the driver may not accept.
MONGO_TIMEOUT_MS: Final[int] = 5000
MONGO_SERVER_SELECTION_TIMEOUT_MS: Final[int] = 5000
MONGO_CONNECT_TIMEOUT_MS: Final[int] = 5000
MONGO_SOCKET_TIMEOUT_MS: Final[int] = 20000

# Driver-level document fields and operators the repositories filter, sort and mutate on
# (spec 0050). Selectors are built from these names, never from inline literals, so a
# rename of the audit envelope is a one-line change here.
MODEL_ID_FIELD: Final[str] = "id"
#: Mongo's primary-key field; the model ``id`` rides it as a string (spec 0003).
MONGO_ID_FIELD: Final[str] = "_id"
IS_ACTIVE_FIELD: Final[str] = "is_active"
CREATED_AT_FIELD: Final[str] = "created_at"
UPDATED_AT_FIELD: Final[str] = "updated_at"
UPDATED_BY_FIELD: Final[str] = "updated_by"
MONGO_SET_OPERATOR: Final[str] = "$set"
#: Ascending sort direction as the driver spells it.
SORT_ASCENDING: Final[int] = 1
#: The one listing order every paged read uses: creation time, then id as the tiebreak
#: (uuid-hex ids carry no time order, so ``_id`` alone would not be chronological).
LISTING_SORT: Final[tuple[tuple[str, int], ...]] = (
    (CREATED_AT_FIELD, SORT_ASCENDING),
    (MONGO_ID_FIELD, SORT_ASCENDING),
)
