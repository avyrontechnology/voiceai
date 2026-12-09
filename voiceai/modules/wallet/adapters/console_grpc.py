"""Adapter boundary for the console-core gRPC client (ports-and-adapters §3.1).

voiceai/modules/** may only import legacy voiceai.* packages from within an
adapters/ directory (tests/arch/test_layer_contract.py). This is that
boundary for wallet's use of it — service.py and container.py import from
here, never from voiceai.grpc_client directly.
"""

from __future__ import annotations

from voiceai.grpc_client.client_services.wallet_service_client import (
    WalletServiceClient,
    get_wallet_service_client,
)

__all__ = [
    "WalletServiceClient",
    "get_wallet_service_client",
]
