"""One-button Talko link (spec 0090): console-core issues a key, the engine connects, failure revokes."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voiceai.modules.voice import controller

PARTNER = "10101010-1010-1010-1010-101010101010"


def _principal(tenant=PARTNER):
    return MagicMock(tenant_id=tenant, email="a@x.com")


def _issuance(enabled=True, partner=PARTNER):
    m = MagicMock()
    m.enabled.return_value = enabled
    m.issue_key = AsyncMock(
        return_value={"key_id": "k1", "key": "ck_live_secret", "key_prefix": "ck_live_ab", "partner_id": partner}
    )
    m.revoke_key = AsyncMock(return_value=True)
    m.TALKO_LINK_SCOPES = ["talko:*"]
    m.TALKO_AUDIENCE = "talko"
    m.TALKO_LINK_TTL_DAYS = 30
    return m


async def _call(service, issuance, tenant=PARTNER):
    with patch.object(controller, "central_issuance", issuance), patch.object(
        controller, "_require_scope", AsyncMock(return_value=_principal(tenant))
    ):
        return await controller.link_talko_partner(
            payload=controller.LinkTalkoPartnerRequest(display_name="Acme"),
            request=MagicMock(),
            auth=MagicMock(),
            service=service,
        )


def _service(view=None, error=None):
    s = MagicMock()
    s.connect_partner = AsyncMock(side_effect=error, return_value=view)
    return s


@pytest.mark.asyncio
async def test_link_issues_short_lived_talko_key_and_connects():
    view = MagicMock()
    view.model_dump.return_value = {"partner_id": PARTNER}
    service, issuance = _service(view), _issuance()
    resp = await _call(service, issuance)
    assert resp.status_code == 201
    kw = issuance.issue_key.call_args.kwargs
    assert kw["user_email"] == "a@x.com" and kw["audiences"] == ["talko"] and kw["scopes"] == ["talko:*"] and kw["expires_in_days"] == 30
    payload = service.connect_partner.call_args.kwargs["payload"]
    assert payload.talko_api_key == "ck_live_secret" and payload.partner_id == PARTNER
    issuance.revoke_key.assert_not_called()
    assert "ck_live_secret" not in resp.body.decode()  # the key is never returned to the browser


@pytest.mark.asyncio
async def test_link_revokes_the_key_when_connect_fails():
    issuance = _issuance()
    with pytest.raises(RuntimeError):
        await _call(_service(error=RuntimeError("talko down")), issuance)
    issuance.revoke_key.assert_awaited_once()
    assert issuance.revoke_key.call_args.kwargs["user_email"] == "a@x.com" and issuance.revoke_key.call_args.kwargs["key_id"] == "k1"


@pytest.mark.asyncio
async def test_link_refused_when_central_issuance_is_off():
    for issuance in (_issuance(enabled=False),):
        service = _service()
        resp = await _call(service, issuance, tenant="default")
        assert resp.status_code >= 400
        issuance.issue_key.assert_not_called()
        service.connect_partner.assert_not_called()
    assert json.loads(resp.body)["ok"] is False
