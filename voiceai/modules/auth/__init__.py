"""Auth module: platform authentication + authorization, strangler tranche C (spec 0005).

``__all__`` here is the ONLY surface other code may import from this package; the
layer-contract test enforces that mechanically (AGENTS.md §3.1). The legacy
``voiceai.platform.auth`` keeps working through same-named delegators until the
cutover endgame.
"""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.auth.constants import MODULE_NAME, SESSION_COOKIE
from voiceai.modules.auth.controller import request_principal, router
from voiceai.modules.auth.errors import (
    AuthError,
    AuthNotFoundError,
    ForbiddenError,
    InvalidCredentialsError,
    InviteInvalidError,
    TooManyAttemptsError,
)
from voiceai.modules.auth.exceptions import (
    ensure_authenticated,
    ensure_found,
    ensure_invite_valid,
    ensure_permitted,
)
from voiceai.modules.auth.models.principal import Principal
from voiceai.modules.auth.ports import AuthStorePort
from voiceai.modules.auth.service import AuthService

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-identity",
    slack_channel="#squad-identity",
    runbook_path="voiceai/modules/auth/RUNBOOK.md",
    # Raised from 8000: console-core migration Phase 1 (console_identity.py +
    # tests) measured at 8042; headroom left for Phases 3-4 (RBAC permission
    # mapping, API-key cutover), which land in this same module.
    # Raised again from 8200: Phase 4's API-key consumption-only additions
    # (console_identity.py's _api_key_principal, tests) measured at 8219;
    # headroom left for the migration's remaining phases, which land in
    # this same module.
    # Raised again from 8350: Phase B of the console-core write-RPC
    # migration (service_admin.py's invite/accept_invite/set_user_role/
    # delete_user/change_password delegation, plus tests) measured at
    # 8898; small headroom left for Phase C (talko) if it ever touches
    # this module.
    # Raised again from 9000: closing the invite-delegation gap
    # (list_invites/delete_invite now also delegate to console-core, plus
    # their tests) measured at 9125.
    # Raised again from 9200: ConsolePrincipalResolver gained a local-
    # AuthService fallback (console_identity.py) plus its tests, fixing
    # the session/JWT validation gap found scoping Phase D's cutover —
    # measured at 9254.
    # Raised again from 9300: AuthService.owns_bearer_jwt_signature lets
    # the resolver tell "unrecognized" apart from "ours, just revoked" so
    # a console-core outage can't turn a clean 401 into a 500 — measured
    # at 9314.
    # Raised again from 9400: centralized login now also honors
    # console-core's is_obotaai_enabled flag (spec-0082), not just
    # is_active, plus its dedicated test module — measured at 9553.
    max_lines=9600,
)

__all__ = [
    "MODULE",
    "AuthError",
    "AuthNotFoundError",
    "AuthService",
    "AuthStorePort",
    "ForbiddenError",
    "InviteInvalidError",
    "InvalidCredentialsError",
    "TooManyAttemptsError",
    "Principal",
    "SESSION_COOKIE",
    "request_principal",
    "ensure_authenticated",
    "ensure_found",
    "ensure_invite_valid",
    "ensure_permitted",
]
