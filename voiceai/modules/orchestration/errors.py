"""Orchestration error types (AGENTS.md rule 1c)."""

from __future__ import annotations

from typing import ClassVar

from voiceai.common.constants import HTTP_BAD_REQUEST, HTTP_CONFLICT, HTTP_NOT_FOUND
from voiceai.common.errors import AppError, ErrorCode

__all__ = ["RouteConflictError", "RouteInvalidError", "RouteNotFoundError", "RoutingError"]


class RoutingError(AppError):
    """Base of the orchestration-module error hierarchy."""


class RouteNotFoundError(RoutingError):
    """An unknown/foreign route was addressed.

    Fail-closed with no oracle: unknown and foreign routes answer the same
    404, so callers cannot probe for other tenants' rows.
    """

    code: ClassVar[ErrorCode] = ErrorCode.NOT_FOUND
    http_status: ClassVar[int] = HTTP_NOT_FOUND


class RouteInvalidError(RoutingError):
    """A route the domain rejects before any store write (self-reference, unknown agent)."""

    code: ClassVar[ErrorCode] = ErrorCode.INVALID_REQUEST
    http_status: ClassVar[int] = HTTP_BAD_REQUEST


class RouteConflictError(RoutingError):
    """A route to this exact (parent, child) pair already exists."""

    code: ClassVar[ErrorCode] = ErrorCode.CONFLICT
    http_status: ClassVar[int] = HTTP_CONFLICT
