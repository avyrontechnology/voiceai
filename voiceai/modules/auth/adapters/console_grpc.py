"""Adapter boundary for the console-core gRPC client (ports-and-adapters §3.1).

voiceai/modules/** may only import legacy voiceai.* packages from within an
adapters/ directory (tests/arch/test_layer_contract.py). This is that
boundary for the console-core gRPC client — service.py and controller.py
import from here, never from voiceai.grpc_client directly.
"""

from __future__ import annotations

from voiceai.grpc_client.client_services.auth_service_client import (
    TalkoAuthServiceClient,
    get_talko_auth_service_client,
)

__all__ = ["TalkoAuthServiceClient", "get_talko_auth_service_client"]
