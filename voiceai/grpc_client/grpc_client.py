"""gRPC client base for console-core communication.

Mirrors talko's TalkoGRPCClient: provides a shared async gRPC channel to
console-core with retry logic and optional TLS.
"""

from __future__ import annotations

import asyncio

import grpc
from grpc.aio import AioRpcError

from voiceai.core.environment import get_environment
from voiceai.grpc_client.auth_interceptor import TalkoApiKeyClientInterceptor
from voiceai.grpc_client.console_ids import console_id_str

logger = None  # Will be set by module init


class TalkoGRPCClient:
    """Base class for talko -> console-core gRPC clients.

    Provides a shared async gRPC channel to console-core with retry logic
    and optional TLS. Console-core carries all IDs as UUIDs exposed over
    proto3 ``string`` fields.
    """

    MAX_RETRIES = 3
    RETRY_DELAY = 2

    def __init__(
        self,
        server_address: str | None = None,
        *,
        host: str | None = None,
        port: str | None = None,
        api_key: str | None = None,
        default_timeout: float | None = None,
    ):
        """Defaults to console-core; pass host/port/api_key to point at a
        different gRPC server (e.g. talko's own PartnerTelephonyService)."""
        env = get_environment()
        resolved_host = host or env.console_grpc_host or "localhost"
        resolved_port = port or env.console_grpc_port or "50051"
        self.server_address = server_address or f"{resolved_host}:{resolved_port}"
        self.api_key = api_key or env.console_grpc_api_key or "talko-key"
        self.default_timeout = default_timeout if default_timeout is not None else env.console_grpc_timeout_s
        self.channel = self.create_channel(self.server_address)

    def create_channel(self, server_address: str):
        """Create an insecure gRPC channel to the given address, with the
        shared API key attached to every call via an auth interceptor, and
        a default per-call deadline so an unreachable server fails fast."""
        logger = get_logger("grpc_client")
        logger.info(f"Creating an insecure gRPC channel to: {server_address}")
        auth_interceptor = TalkoApiKeyClientInterceptor(api_key=self.api_key, default_timeout=self.default_timeout)
        return grpc.aio.insecure_channel(server_address, interceptors=[auth_interceptor])

    async def close_channel(self):
        """Close the gRPC channel."""
        if self.channel:
            await self.channel.close()

    @staticmethod
    def call_with_retry(func):
        """Retry wrapper for gRPC calls.

        Retries on gRPC errors up to MAX_RETRIES times with RETRY_DELAY
        between attempts. Returns None if all attempts fail.
        """

        async def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(TalkoGRPCClient.MAX_RETRIES):
                try:
                    return await func(*args, **kwargs)
                except grpc.aio.AioRpcError as exc:
                    last_exc = exc
                    logger.error(f"gRPC error in {func.__name__}: {exc}")
                    if attempt < TalkoGRPCClient.MAX_RETRIES - 1:
                        logger.info(
                            f"Retrying {func.__name__} (attempt {attempt + 2}/{TalkoGRPCClient.MAX_RETRIES})"
                        )
                        await asyncio.sleep(TalkoGRPCClient.RETRY_DELAY)
                    else:
                        logger.error(f"Failed to execute {func.__name__} after {TalkoGRPCClient.MAX_RETRIES} attempts")
                        return None
            return None

        return wrapper


def get_logger(name: str):
    """Get a logger instance."""
    import logging

    return logging.getLogger(name)


# Module-level logger
logger = get_logger("grpc_client")
