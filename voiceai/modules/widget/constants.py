"""Widget module constants (AGENTS.md rule 1a). Spec 0038 Phase E: embeddable chat."""

from __future__ import annotations

from typing import Final

MODULE_NAME: Final[str] = "widget"
WIDGET_TAG: Final[str] = "widget"

#: Admin routes (credentialed, mounted the normal module way — `prefix=API_PREFIX`).
WIDGET_SECRET_PATH: Final[str] = "/widget/secrets/{agent_id}"
WIDGET_SECRET_ROTATE_PATH: Final[str] = "/widget/secrets/{agent_id}/rotate"

#: Public route path, relative to `WIDGET_PUBLIC_PATH_PREFIX` below (no `API_PREFIX`
#: composition — `app_factory.py` mounts this router at the full prefix directly,
#: since that full prefix is exactly what the path-scoped CORS policy matches on).
WIDGET_PUBLIC_CHAT_PATH: Final[str] = "/chat/{agent_id}"

AUTHORIZATION_HEADER: Final[str] = "authorization"
SCOPE_PLATFORM_READ: Final[str] = "platform:read"
SCOPE_PLATFORM_WRITE: Final[str] = "platform:write"
SCOPE_REQUIRED_TEMPLATE: Final[str] = "Requires {scope} scope"

#: Natural-key prefix for a minted secret's own id pin — never the secret value.
WIDGET_SECRET_ID_PREFIX: Final[str] = "wgt"

#: Transport for the public chat route: a custom header, never a query string
#: (query strings land in access logs and `Referer` headers; this one lives
#: only in the request body/headers, same as `Authorization` everywhere else).
WIDGET_SECRET_HEADER: Final[str] = "x-widget-secret"

#: CORS/CSP perimeter: only paths under this prefix get the public,
#: non-credentialed CORS policy (`app_factory.py`'s `_add_cors`) — the admin
#: secret-management routes stay on the main app's credentialed policy.
WIDGET_PUBLIC_PATH_PREFIX: Final[str] = "/api/v1/public/widget"

#: Client-safe messages (AGENTS.md §4 error opacity).
AGENT_UNKNOWN_MESSAGE: Final[str] = "Agent not found"
SECRET_NOT_FOUND_MESSAGE: Final[str] = "No widget secret exists for this agent"
SECRET_ALREADY_EXISTS_MESSAGE: Final[str] = "A widget secret already exists for this agent — rotate it instead"
SECRET_INVALID_MESSAGE: Final[str] = "Invalid or revoked widget secret"
