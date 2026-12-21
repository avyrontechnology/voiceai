"""Issue and revoke partner API keys at console-core on the engine's behalf (spec 0090 phase C/D).

The engine never stores these keys: console-core returns the raw secret once and keeps only
its hash. Callers must check :func:`enabled` and :func:`partner_uuid` first; every function
here raises on failure so a caller never believes a key exists when it does not.
"""

from __future__ import annotations

from uuid import UUID
from datetime import datetime, timedelta, timezone

from voiceai.common.errors import ConfigurationError
from voiceai.common.logger import get_logger
from voiceai.core.environment import get_environment
from voiceai.modules.auth.adapters.console_grpc import get_api_key_service_client

logger = get_logger(__name__)

OBOTAAI_AUDIENCE = "obotaai"
TALKO_AUDIENCE = "talko"
#: The catalog's everything scope: the engine treats "*" as owner-level, Talko treats it as every route.
FULL_ACCESS_SCOPE = "*"
#: Talko link keys: the engine only dials and lists DIDs, but the scope is the whole Talko surface
#: the partner already trusts the engine with; narrowed per-route scopes are a later tightening.
TALKO_LINK_SCOPES = ["talko:*"]
TALKO_LINK_TTL_DAYS = 30


def enabled() -> bool:
    env = get_environment()
    return bool(env.central_key_issuance and env.service_key_issuer_secret)


def console_user_id(user_id: str | None) -> str:
    """The principal's id if it is a console user UUID (central login), else ''. Engine-local ids are not."""
    try:
        return str(UUID(str(user_id)))
    except (ValueError, TypeError, AttributeError):
        return ""


def _expiry_ms(days: int | None) -> int:
    if not days:
        return 0
    return int((datetime.now(timezone.utc) + timedelta(days=days)).timestamp() * 1000)


async def issue_key(
    *,
    user_email: str,
    user_id: str | None = None,
    name: str,
    scopes: list[str],
    audiences: list[str],
    expires_in_days: int | None,
) -> dict:
    """Mint a key at console-core for the signed-in user's own partner.

    Returns ``{key_id, key, key_prefix, partner_id}``; ``key`` is shown once. Raises when console-core
    refuses (no matching console user, wrong secret): the engine never falls back to its own store.
    """
    if not enabled():
        raise ConfigurationError("Central key issuance is not enabled.")
    return await get_api_key_service_client().issue_service_key(
        issuer_secret=get_environment().service_key_issuer_secret,
        user_email=user_email,
        user_id=console_user_id(user_id),
        description=name,
        scopes=scopes,
        audiences=audiences,
        expires_at_ms=_expiry_ms(expires_in_days),
    )


async def list_keys(*, user_email: str, user_id: str | None = None) -> list[dict]:
    if not enabled():
        raise ConfigurationError("Central key issuance is not enabled.")
    return await get_api_key_service_client().list_service_keys(
        issuer_secret=get_environment().service_key_issuer_secret,
        user_email=user_email,
        user_id=console_user_id(user_id),
    )


async def revoke_key(*, user_email: str, key_id: str, user_id: str | None = None) -> bool:
    if not enabled():
        raise ConfigurationError("Central key issuance is not enabled.")
    return await get_api_key_service_client().revoke_service_key(
        issuer_secret=get_environment().service_key_issuer_secret,
        user_email=user_email,
        user_id=console_user_id(user_id),
        key_id=key_id,
    )


def to_api_key(row: dict):
    """Console-core key row -> the engine's list model (metadata only, never a secret)."""
    from voiceai.modules.auth.models.apikey import ApiKey

    def _dt(ms: int):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc) if ms else None

    created = _dt(row.get("created_at_ms") or 0)
    extra = {"created_at": created} if created else {}
    return ApiKey(
        key_id=row["key_id"],
        name=row.get("name") or "Untitled key",
        prefix=row.get("prefix") or "",
        scopes=list(row.get("scopes") or []),
        expires_at=_dt(row.get("expires_at_ms") or 0),
        **extra,
    )
