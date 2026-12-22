"""Lead-list error types (AGENTS.md rule 1c)."""

from __future__ import annotations

from typing import ClassVar

from voiceai.common.constants import HTTP_BAD_REQUEST, HTTP_CONFLICT, HTTP_NOT_FOUND
from voiceai.common.errors import AppError, ErrorCode

__all__ = [
    "LeadListConflictError",
    "LeadListError",
    "LeadListInvalidError",
    "LeadListNotFoundError",
    "LeadNotFoundError",
]


class LeadListError(AppError):
    """Base of the lead_lists-module hierarchy."""


class LeadListNotFoundError(LeadListError):
    """An unknown/foreign lead list was addressed.

    Fail-closed with no oracle: unknown and foreign lists answer the same
    404, so callers cannot probe for other tenants' rows.
    """

    code: ClassVar[ErrorCode] = ErrorCode.NOT_FOUND
    http_status: ClassVar[int] = HTTP_NOT_FOUND


class LeadNotFoundError(LeadListError):
    """The addressed lead does not exist in this list (or was removed)."""

    code: ClassVar[ErrorCode] = ErrorCode.NOT_FOUND
    http_status: ClassVar[int] = HTTP_NOT_FOUND


class LeadListInvalidError(LeadListError):
    """A CSV upload the domain rejects before any store write (bad mapping, empty, too large)."""

    code: ClassVar[ErrorCode] = ErrorCode.INVALID_REQUEST
    http_status: ClassVar[int] = HTTP_BAD_REQUEST


class LeadListConflictError(LeadListError):
    """A delete was attempted on a list still referenced by a running batch."""

    code: ClassVar[ErrorCode] = ErrorCode.CONFLICT
    http_status: ClassVar[int] = HTTP_CONFLICT
