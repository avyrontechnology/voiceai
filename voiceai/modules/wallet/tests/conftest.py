"""Wallet-test hygiene: per-test resets (T1 colocated-test template, copied for T5).

Shared doubles (`arch_environment`, `client_factory`, `arch_app`, ...) resolve from
the repo-root `conftest.py` by fixture name — this file owns only the autouse hooks
every module tree needs, so a test here can never leak env or request-id state.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from voiceai.common.logger import set_request_id
from voiceai.core.environment import reset_environment
from voiceai.grpc_client.client_services.api_key_service_client import reset_api_key_service_client
from voiceai.grpc_client.client_services.auth_service_client import reset_talko_auth_service_client
from voiceai.grpc_client.client_services.partner_telephony_client import reset_talko_partner_telephony_client
from voiceai.grpc_client.client_services.wallet_service_client import reset_wallet_service_client


@pytest.fixture(autouse=True)
def reset_environment_cache() -> Iterator[None]:
    """Drop the cached `Environment` around every test so env vars cannot leak between them."""
    reset_environment()
    yield
    reset_environment()


@pytest.fixture(autouse=True)
def reset_request_id() -> Iterator[None]:
    """Clear the correlation contextvar after each test: it lives in the thread's context."""
    yield
    set_request_id(None)


@pytest.fixture(autouse=True)
def reset_grpc_client_singletons() -> Iterator[None]:
    """Drop every cached console gRPC client singleton around each test.

    Each singleton's channel binds to whichever asyncio event loop is
    running at construction time; pytest-asyncio gives each test function
    its own, so a client built in one test and reused in the next raises
    `RuntimeError: Event loop is closed`. `ConsoleAuthMiddleware` being
    the sole identity middleware (Phase D cutover) means far more tests
    now reach these singletons on an unrecognized credential than before.
    """
    reset_api_key_service_client()
    reset_talko_auth_service_client()
    reset_talko_partner_telephony_client()
    reset_wallet_service_client()
    yield
    reset_api_key_service_client()
    reset_talko_auth_service_client()
    reset_talko_partner_telephony_client()
    reset_wallet_service_client()
