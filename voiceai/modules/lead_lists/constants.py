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
LEAD_ITEM_PATH: Final[str] = "/lead-lists/{lead_list_id}/leads/{lead_id}"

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

#: Limits for a hand-edited lead (spec 0095), mirroring what a campaign recipient accepts.
MIN_PHONE_DIGITS: Final[int] = 7
MAX_CUSTOM_FIELDS: Final[int] = 30
MAX_FIELD_KEY_LENGTH: Final[int] = 64
MAX_FIELD_VALUE_LENGTH: Final[int] = 500
MAX_LEAD_NAME_LENGTH: Final[int] = 200
LEAD_UNKNOWN_MESSAGE: Final[str] = "Lead not found"
LEAD_PHONE_INVALID_MESSAGE: Final[str] = "Phone number is not valid"
LEAD_PHONE_DUPLICATE_MESSAGE: Final[str] = "This phone number is already in the list"
LEAD_FIELDS_INVALID_MESSAGE: Final[str] = "Custom fields have an empty or oversized name or value, or too many fields"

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
