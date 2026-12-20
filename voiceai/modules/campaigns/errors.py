"""Campaign error types (AGENTS.md rule 1c)."""

from __future__ import annotations

from typing import ClassVar

from voiceai.common.constants import (
    HTTP_BAD_REQUEST,
    HTTP_CONFLICT,
    HTTP_NOT_FOUND,
    HTTP_SERVICE_UNAVAILABLE,
    HTTP_UNAUTHORIZED,
)
from voiceai.common.errors import AppError, ErrorCode

__all__ = [
    "CampaignConflictError",
    "CampaignError",
    "CampaignInvalidError",
    "CampaignNotFoundError",
    "CampaignSignatureError",
    "CampaignUnavailableError",
]


class CampaignError(AppError):
    """Base of the campaigns hierarchy."""


class CampaignNotFoundError(CampaignError):
    """Unknown, foreign or flag-disabled: all answer the same 404 (no oracle)."""

    code: ClassVar[ErrorCode] = ErrorCode.NOT_FOUND
    http_status: ClassVar[int] = HTTP_NOT_FOUND


class CampaignInvalidError(CampaignError):
    """A request the domain rejects before any write."""

    code: ClassVar[ErrorCode] = ErrorCode.INVALID_REQUEST
    http_status: ClassVar[int] = HTTP_BAD_REQUEST


class CampaignConflictError(CampaignError):
    """Illegal state transition or out-of-order upload chunk."""

    code: ClassVar[ErrorCode] = ErrorCode.CONFLICT
    http_status: ClassVar[int] = HTTP_CONFLICT


class CampaignUnavailableError(CampaignError):
    """Storage backend for this deployment is not wired yet."""

    code: ClassVar[ErrorCode] = ErrorCode.DEPENDENCY_UNAVAILABLE
    http_status: ClassVar[int] = HTTP_SERVICE_UNAVAILABLE


class CampaignSignatureError(CampaignError):
    """Outcome webhook failed authentication. One uniform answer, whatever the reason."""

    code: ClassVar[ErrorCode] = ErrorCode.UNAUTHORIZED
    http_status: ClassVar[int] = HTTP_UNAUTHORIZED
