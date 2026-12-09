"""PSTN CDR webhook tests: talko's call-outcome relay over the real app factory.

Mirrors ``test_inbound_webhook.py``'s shape: a real app via ``create_app``, no
session/API-key auth — authenticity is a shared secret header, same as every
other vendor-webhook route in this module.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from voiceai.core.app_factory import create_app
from voiceai.core.container import build_container
from voiceai.core.environment import Environment

BASE = "http://talko.test"
PATH = "/api/v1/pstn-cdr"
SECRET = "pstn-cdr-relay-secret-for-tests"

PAYLOAD: dict[str, Any] = {
    "vendor": "piopiy",
    "call_id": "req_abc123",
    "partner_id": 12,
    "did_number": "911234567890",
    "phone": "919876543210",
    "duration_seconds": 42,
    "hangup_by": "caller",
    "call_status": "answered",
    "hangup_cause": "NORMAL_CLEARING",
    "call_recording": "https://example.test/rec.mp3",
    "call_date_time": 1700000000000,
}


def _app(secret: str = SECRET) -> Any:
    env = Environment(pstn_cdr_webhook_secret=secret)
    container = build_container(env)
    return create_app(env=env, container=container)


@pytest.fixture
def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=_app()), base_url=BASE)


async def test_valid_secret_is_accepted(client: AsyncClient) -> None:
    response = await client.post(PATH, json=PAYLOAD, headers={"X-Webhook-Secret": SECRET})
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["status"] == "received"
    assert body["data"]["call_id"] == PAYLOAD["call_id"]


async def test_wrong_secret_is_rejected(client: AsyncClient) -> None:
    response = await client.post(PATH, json=PAYLOAD, headers={"X-Webhook-Secret": "wrong"})
    assert response.status_code == 401


async def test_missing_secret_header_is_rejected(client: AsyncClient) -> None:
    response = await client.post(PATH, json=PAYLOAD)
    assert response.status_code == 401


async def test_unconfigured_secret_rejects_every_delivery() -> None:
    """Empty secret (the default) fails closed — never silently accepts."""
    client = AsyncClient(transport=ASGITransport(app=_app(secret="")), base_url=BASE)
    response = await client.post(PATH, json=PAYLOAD, headers={"X-Webhook-Secret": ""})
    assert response.status_code == 401


async def test_malformed_payload_is_rejected(client: AsyncClient) -> None:
    """Missing required fields (call_id, partner_id) -> 422, not a 500."""
    response = await client.post(PATH, json={"vendor": "piopiy"}, headers={"X-Webhook-Secret": SECRET})
    assert response.status_code == 422


async def test_route_is_mounted() -> None:
    app = _app()
    paths = {getattr(route, "path", "") for route in app.routes}
    assert PATH in paths
