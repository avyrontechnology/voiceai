from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voiceai.modules.auth import key_mirror
from voiceai.modules.auth.models.apikey import ApiKey

PARTNER = "10101010-1010-1010-1010-101010101010"


def _key(expires_at: datetime | None = None, key_hash: str | None = None) -> ApiKey:
    return ApiKey(
        key_id="key_1", name="relay", prefix="sk_live_ab12", scopes=["calls:read"],
        expires_at=expires_at, key_hash=key_hash,
    )


@pytest.fixture
def client():
    c = MagicMock()
    c.mirror_api_key = AsyncMock(return_value=True)
    with patch.object(key_mirror, "get_api_key_service_client", return_value=c):
        yield c


def _flag(on):
    return patch.object(key_mirror, "get_environment", return_value=MagicMock(central_key_mirror=on))


@pytest.mark.asyncio
async def test_off_by_default_never_calls_console(client):
    with _flag(False):
        assert await key_mirror.mirror_key_created(_key(), PARTNER) is False
        assert await key_mirror.mirror_key_revoked("key_1") is False
    client.mirror_api_key.assert_not_called()


@pytest.mark.asyncio
async def test_created_sends_metadata_only(client):
    exp = datetime(2027, 1, 1, tzinfo=timezone.utc)
    with _flag(True):
        assert await key_mirror.mirror_key_created(_key(expires_at=exp, key_hash="secret-hash"), PARTNER) is True
    kwargs = client.mirror_api_key.call_args.kwargs
    assert kwargs == {
        "action": "upsert", "external_id": "key_1", "partner_id": PARTNER, "name": "relay",
        "prefix": "sk_live_ab12", "scopes": ["calls:read"], "expires_at_ms": int(exp.timestamp() * 1000),
    }
    assert "secret-hash" not in str(kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant", ["default", "system", "", None])
async def test_non_partner_tenants_are_not_mirrored(client, tenant):
    with _flag(True):
        assert await key_mirror.mirror_key_created(_key(), tenant) is False
    client.mirror_api_key.assert_not_called()


@pytest.mark.asyncio
async def test_never_expires_sends_zero(client):
    with _flag(True):
        await key_mirror.mirror_key_created(_key(), PARTNER)
    assert client.mirror_api_key.call_args.kwargs["expires_at_ms"] == 0


@pytest.mark.asyncio
async def test_console_outage_is_swallowed(client):
    client.mirror_api_key.side_effect = RuntimeError("console down")
    with _flag(True):
        assert await key_mirror.mirror_key_created(_key(), PARTNER) is False
        assert await key_mirror.mirror_key_revoked("key_1") is False


@pytest.mark.asyncio
async def test_revoke_sends_only_the_id(client):
    with _flag(True):
        assert await key_mirror.mirror_key_revoked("key_1") is True
    client.mirror_api_key.assert_awaited_once_with(action="revoke", external_id="key_1")
