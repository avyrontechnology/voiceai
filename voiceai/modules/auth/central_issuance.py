"""Issue and revoke partner API keys at console-core on the engine's behalf (spec 0090 phase C/D).

The engine never stores these keys: console-core returns the raw secret once and keeps only
its hash. Callers must check :func:`enabled` and :func:`partner_uuid` first; every function
here raises on failure so a caller never believes a key exists when it does not.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from voiceai.common.errors import ConfigurationError
from voiceai.common.logger import get_logger
from voiceai.core.environment import get_environment
from voiceai.modules.auth.adapters.console_grpc import get_api_key_service_client

logger = get_logger(__name__)

OBOTAAI_AUDIENCE = "obotaai"
TALKO_AUDIENCE = "talko"
#: Talko link keys: the engine only dials and lists DIDs, but the scope is the whole Talko surface
#: the partner already trusts the engine with; narrowed per-route scopes are a later tightening.
TALKO_LINK_SCOPES = ["talko:*"]
TALKO_LINK_TTL_DAYS = 30


def enabled() -> bool:
    env = get_environment()
    return bool(env.central_key_issuance and env.service_key_issuer_secret)


def partner_uuid(tenant_id: str | None) -> str | None:
    """Console partner ids are UUIDs; engine-local tenants ("default") cannot own central keys."""
    try:
        return str(UUID(str(tenant_id)))
    except (ValueError, TypeError, AttributeError):
        return None


def _expiry_ms(days: int | None) -> int:
    if not days:
        return 0
    return int((datetime.now(timezone.utc) + timedelta(days=days)).timestamp() * 1000)


async def issue_key(
    *, partner_id: str, name: str, scopes: list[str], audiences: list[str], expires_in_days: int | None
) -> dict:
    """Mint a key at console-core. Returns ``{key_id, key, key_prefix}``; ``key`` is shown once."""
    if not enabled():
        raise ConfigurationError("Central key issuance is not enabled.")
    return await get_api_key_service_client().issue_service_key(
        issuer_secret=get_environment().service_key_issuer_secret,
        partner_id=partner_id,
        description=name,
        scopes=scopes,
        audiences=audiences,
        expires_at_ms=_expiry_ms(expires_in_days),
    )


async def revoke_key(*, partner_id: str, key_id: str) -> bool:
    if not enabled():
        return False
    return await get_api_key_service_client().revoke_service_key(
        issuer_secret=get_environment().service_key_issuer_secret, partner_id=partner_id, key_id=key_id
    )
