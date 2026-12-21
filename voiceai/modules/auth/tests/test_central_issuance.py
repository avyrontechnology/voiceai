from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voiceai.common.errors import ConfigurationError
from voiceai.modules.auth import central_issuance


def _env(on=True, secret="s3cret"):
    return patch.object(
        central_issuance, "get_environment",
        return_value=MagicMock(central_key_issuance=on, service_key_issuer_secret=secret),
    )


@pytest.fixture
def client():
    c = MagicMock()
    c.issue_service_key = AsyncMock(
        return_value={"key_id": "k1", "key": "ck_live_x", "key_prefix": "ck_live_ab", "partner_id": "p1"}
    )
    c.revoke_service_key = AsyncMock(return_value=True)
    c.list_service_keys = AsyncMock(return_value=[])
    with patch.object(central_issuance, "get_api_key_service_client", return_value=c):
        yield c


def test_enabled_needs_flag_and_secret():
    with _env(on=False):
        assert not central_issuance.enabled()
    with _env(secret=""):
        assert not central_issuance.enabled()
    with _env():
        assert central_issuance.enabled()


@pytest.mark.asyncio
async def test_issue_resolves_partner_by_email_and_passes_secret(client):
    with _env():
        out = await central_issuance.issue_key(
            user_email="a@x.com", name="n", scopes=["talko:*"], audiences=["talko"], expires_in_days=30
        )
    assert out["key"] == "ck_live_x"
    kw = client.issue_service_key.call_args.kwargs
    assert kw["user_email"] == "a@x.com" and "partner_id" not in kw
    assert kw["issuer_secret"] == "s3cret" and kw["expires_at_ms"] > 0


@pytest.mark.asyncio
async def test_every_operation_refuses_when_disabled_instead_of_falling_back(client):
    with _env(on=False):
        with pytest.raises(ConfigurationError):
            await central_issuance.issue_key(user_email="a@x.com", name="n", scopes=["a"], audiences=["b"], expires_in_days=None)
        with pytest.raises(ConfigurationError):
            await central_issuance.list_keys(user_email="a@x.com")
        with pytest.raises(ConfigurationError):
            await central_issuance.revoke_key(user_email="a@x.com", key_id="k1")
    client.issue_service_key.assert_not_called()


@pytest.mark.asyncio
async def test_list_and_revoke_use_the_email(client):
    with _env():
        await central_issuance.list_keys(user_email="a@x.com")
        assert await central_issuance.revoke_key(user_email="a@x.com", key_id="k1") is True
    assert client.list_service_keys.call_args.kwargs["user_email"] == "a@x.com"
    assert client.revoke_service_key.call_args.kwargs["user_email"] == "a@x.com"


def test_to_api_key_maps_metadata_only():
    key = central_issuance.to_api_key(
        {"key_id": "k1", "name": "relay", "prefix": "ck_live_ab", "scopes": ["a"], "expires_at_ms": 0, "created_at_ms": 1735689600000}
    )
    assert key.key_id == "k1" and key.prefix == "ck_live_ab" and key.expires_at is None
    assert key.created_at.year == 2025
    assert not hasattr(key, "secret")


def test_console_user_id_only_passes_real_uuids():
    uid = "44444444-4444-4444-4444-444444444444"
    assert central_issuance.console_user_id(uid) == uid
    assert central_issuance.console_user_id("usr_ab12cd") == ""  # engine-local id is never sent as a console id
    assert central_issuance.console_user_id(None) == ""


@pytest.mark.asyncio
async def test_console_user_id_is_sent_alongside_the_email(client):
    uid = "44444444-4444-4444-4444-444444444444"
    with _env():
        await central_issuance.list_keys(user_email="a@x.com", user_id=uid)
        await central_issuance.list_keys(user_email="a@x.com", user_id="usr_local")
    first, second = client.list_service_keys.call_args_list
    assert first.kwargs["user_id"] == uid
    assert second.kwargs["user_id"] == ""
