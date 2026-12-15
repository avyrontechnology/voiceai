"""Every literal the lead_lists module uses (AGENTS.md rule 1b)."""

from __future__ import annotations

from typing import Final, Literal

#: Module name for the logger, router tags and registry entry.
MODULE_NAME: Final[str] = "lead_lists"

#: Router tag for the lead-list endpoints.
LEAD_LISTS_TAG: Final[str] = "Lead Lists"

#: Route paths (mounted under the API prefix by the app factory).
LEAD_LISTS_PATH: Final[str] = "/lead-lists"
LEAD_LIST_CSV_PATH: Final[str] = "/lead-lists/csv"
LEAD_LIST_ITEM_PATH: Final[str] = "/lead-lists/{lead_list_id}"
LEAD_LIST_LEADS_PATH: Final[str] = "/lead-lists/{lead_list_id}/leads"

#: Scopes (local copy of the retired platform tools-routes scopes — cross-module
#: constant imports are banned, so every module that rides them redeclares the
#: two literal strings; see `modules/tools/constants.py` for the precedent).
SCOPE_PLATFORM_READ: Final[str] = "platform:read"
SCOPE_PLATFORM_WRITE: Final[str] = "platform:write"
SCOPE_REQUIRED_TEMPLATE: Final[str] = "Requires {scope} scope"

#: Local copy of the auth header name (same reasoning as the scopes above).
AUTHORIZATION_HEADER: Final[str] = "authorization"

#: v1 ships CSV upload only (spec: no CRM-sync source exists yet in Obotaai).
SourceType = Literal["csv_upload"]
SyncMode = Literal["snapshot"]
DuplicateOption = Literal["skip", "overwrite", "clone"]

#: Natural-key id prefixes (`new_id(...)`).
LEAD_LIST_ID_PREFIX: Final[str] = "ll"
CAMPAIGN_LEAD_ID_PREFIX: Final[str] = "lead"

#: Document fields the repository filters on (code constants, never literals inline).
LEAD_LIST_ID_FIELD: Final[str] = "lead_list_id"
PHONE_FIELD: Final[str] = "phone"

#: `field_mapping` target keys a CSV column may map onto. `phone` is mandatory;
#: anything else lands in `CampaignLead.custom_fields` verbatim.
PHONE_TARGET: Final[str] = "phone"
NAME_TARGET: Final[str] = "name"

#: Abuse guard on one CSV upload (AGENTS.md §4) — independent of the 1000-entry
#: cap `CreateBatchRequest.entries` enforces at materialization time.
MAX_CSV_ROWS: Final[int] = 50_000

#: Client-visible messages (identifiers only, never secrets or exception text).
LEAD_LIST_UNKNOWN_MESSAGE: Final[str] = "Lead list not found"
LEAD_LIST_REFERENCED_MESSAGE: Final[str] = "Lead list is referenced by a running batch"
CSV_EMPTY_MESSAGE: Final[str] = "CSV has no data rows"
CSV_MAPPING_MISSING_PHONE_MESSAGE: Final[str] = "field_mapping must map a column to 'phone'"
CSV_TOO_LARGE_MESSAGE: Final[str] = "CSV exceeds the maximum row count"
CSV_DECODE_FAILED_MESSAGE: Final[str] = "CSV could not be decoded as UTF-8 text"
FIELD_MAPPING_INVALID_MESSAGE: Final[str] = "field_mapping must be a JSON object of column:target pairs"
DUPLICATE_OPTION_INVALID_MESSAGE: Final[str] = "duplicate_option must be one of: skip, overwrite, clone"

#: Delete response shape (mirrors `modules/tools/constants.py`'s precedent).
STATE_KEY: Final[str] = "state"
STATE_DELETED: Final[str] = "deleted"
