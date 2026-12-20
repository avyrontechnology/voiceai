"""Best-effort mirror of engine API keys into console-core's central registry (spec 0090).

Only metadata crosses (id, name, prefix, scopes, expiry, owning partner) — never the
secret or its hash — and console-core never accepts a mirrored key as a credential.
Failures are logged and swallowed: the engine's own key store stays authoritative and
creating or revoking a key must never fail because the registry is unreachable.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from voiceai.common.logger import get_logger
from voiceai.core.environment import get_environment
from voiceai.modules.auth.adapters.console_grpc import get_api_key_service_client
from voiceai.modules.auth.models.apikey import ApiKey

logger = get_logger(__name__)


def _enabled() -> bool:
    return bool(get_environment().central_key_mirror)


def _partner_uuid(owner_id: str | None) -> str | None:
    """Console partner ids are UUIDs; engine-local tenants ("default", "system") can't be mirrored."""
    try:
        return str(UUID(str(owner_id)))
    except (ValueError, TypeError, AttributeError):
        return None


def _to_ms(value: datetime | None) -> int:
    if value is None:
        return 0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1000)


async def mirror_key_created(key: ApiKey, owner_id: str | None) -> bool:
    """Mirror a newly created key. Returns True only if console-core acknowledged it."""
    if not _enabled():
        return False
    partner_id = _partner_uuid(owner_id)
    if partner_id is None:
        logger.info(f"Key {key.key_id} not mirrored: tenant is not a console partner")
        return False
    try:
        return bool(
            await get_api_key_service_client().mirror_api_key(
                action="upsert",
                external_id=key.key_id,
                partner_id=partner_id,
                name=key.name,
                prefix=key.prefix,
                scopes=list(key.scopes),
                expires_at_ms=_to_ms(key.expires_at),
            )
        )
    except Exception as exc:  # noqa: BLE001 - best effort by design
        logger.warning(f"Key mirror upsert failed for {key.key_id}: {exc}")
        return False


async def mirror_key_revoked(key_id: str) -> bool:
    """Mirror a revocation. Returns True only if console-core acknowledged it."""
    if not _enabled():
        return False
    try:
        return bool(await get_api_key_service_client().mirror_api_key(action="revoke", external_id=key_id))
    except Exception as exc:  # noqa: BLE001 - best effort by design
        logger.warning(f"Key mirror revoke failed for {key_id}: {exc}")
        return False
