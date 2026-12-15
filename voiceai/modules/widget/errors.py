"""Widget error types (AGENTS.md rule 1c)."""

from __future__ import annotations

from typing import ClassVar

from voiceai.common.constants import HTTP_BAD_REQUEST, HTTP_NOT_FOUND, HTTP_UNAUTHORIZED
from voiceai.common.errors import AppError, ErrorCode

__all__ = ["WidgetConflictError", "WidgetError", "WidgetNotFoundError", "WidgetUnauthorizedError"]


class WidgetError(AppError):
    """Base of the widget-module hierarchy."""


class WidgetNotFoundError(WidgetError):
    """An unknown/foreign agent, or one with no widget secret, was addressed.

    Fail-closed with no oracle: unknown, foreign, and never-enabled agents
    all answer the same 404 on the admin surface.
    """

    code: ClassVar[ErrorCode] = ErrorCode.NOT_FOUND
    http_status: ClassVar[int] = HTTP_NOT_FOUND


class WidgetConflictError(WidgetError):
    """Issuing a secret for an agent that already has one (rotate instead)."""

    code: ClassVar[ErrorCode] = ErrorCode.INVALID_REQUEST
    http_status: ClassVar[int] = HTTP_BAD_REQUEST


class WidgetUnauthorizedError(WidgetError):
    """The public chat route's secret was missing, unknown, or revoked.

    Opaque on purpose: this answers identically whether the secret was
    never valid, was revoked, or named an agent that no longer exists — a
    public, anonymous caller gets no signal to probe with.
    """

    code: ClassVar[ErrorCode] = ErrorCode.UNAUTHORIZED
    http_status: ClassVar[int] = HTTP_UNAUTHORIZED
