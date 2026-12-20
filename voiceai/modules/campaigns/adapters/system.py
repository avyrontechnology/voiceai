"""System clock/id adapters and the fail-closed placeholder for deployments without a campaign store."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.errors import CampaignUnavailableError


class SystemClock:
    """Wall clock (UTC)."""

    def now(self) -> datetime:
        """Now."""
        return datetime.now(timezone.utc)


class UuidIds:
    """Random hex ids."""

    def new_id(self) -> str:
        """New id."""
        return uuid.uuid4().hex


class UnavailableStore:
    """Every operation answers 503: used where the durable adapter is not wired, so data is never lost to memory."""

    def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:
        """Return an async callable that raises 503 for any store method."""

        async def _raise(*_: Any, **__: Any) -> Any:  # why: the store protocols differ per method
            raise CampaignUnavailableError(C.UNAVAILABLE_MESSAGE)

        return _raise
