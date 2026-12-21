from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voiceai.common.errors import ConfigurationError
from voiceai.modules.auth import central_issuance

PARTNER = "10101010-1010-1010-1010-101010101010"


def _env(on=True, secret="s3cret"):
    return patch.object(
        central_issuance, "get_environment",
        return_value=MagicMock(central_key_issuance=on, service_key_issuer_secret=secret),
    )


@pytest.fixture
def client():
    c = MagicMock()
    c.issue_service_key = AsyncMock(return_value={"key_id": "k1", "key": "ck_live_x", "key_prefix": "ck_live_ab"})
    c.revoke_service_key = AsyncMock(return_value=True)
    with patch.object(central_issuance, "get_api_key_service_client", return_value=c):
        yield c


def test_enabled_needs_flag_and_secret():
    with _env(on=False):
        assert not central_issuance.enabled()
    with _env(secret=""):
        assert not central_issuance.enabled()
    with _env():
        assert central_issuance.enabled()


def test_partner_uuid_rejects_engine_local_tenants():
    assert central_issuance.partner_uuid(PARTNER) == PARTNER
    assert central_issuance.partner_uuid("default") is None
    assert central_issuance.partner_uuid(None) is None


@pytest.mark.asyncio
async def test_issue_passes_secret_scopes_and_expiry(client):
    with _env():
        out = await central_issuance.issue_key(
            partner_id=PARTNER, name="n", scopes=["talko:*"], audiences=["talko"], expires_in_days=30
        )
    assert out["key"] == "ck_live_x"
    kw = client.issue_service_key.call_args.kwargs
    assert kw["issuer_secret"] == "s3cret" and kw["audiences"] == ["talko"] and kw["expires_at_ms"] > 0


@pytest.mark.asyncio
async def test_issue_refused_when_disabled(client):
    with _env(on=False), pytest.raises(ConfigurationError):
        await central_issuance.issue_key(partner_id=PARTNER, name="n", scopes=["a"], audiences=["b"], expires_in_days=None)
    client.issue_service_key.assert_not_called()


@pytest.mark.asyncio
async def test_revoke_is_noop_when_disabled_and_calls_console_when_on(client):
    with _env(on=False):
        assert await central_issuance.revoke_key(partner_id=PARTNER, key_id="k1") is False
    client.revoke_service_key.assert_not_called()
    with _env():
        assert await central_issuance.revoke_key(partner_id=PARTNER, key_id="k1") is True
