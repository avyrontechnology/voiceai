"""Widget admin wire shapes (spec 0038 Phase E).

The public chat route reuses `voiceai.modules.chat.schemas.PostChatBody`
directly (sibling `__all__` surface, AGENTS.md rule 3.1) — it is the exact
same `{session_id?, message}` shape, no widget-specific fields needed.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["WidgetSecretIssuedView", "WidgetStatusView"]


class WidgetSecretIssuedView(BaseModel):
    """A freshly issued/rotated secret: shown exactly once."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(..., min_length=1)
    secret: str = Field(..., min_length=1)
    iframe_snippet: str = Field(..., min_length=1)
    react_snippet: str = Field(..., min_length=1)


class WidgetStatusView(BaseModel):
    """Whether embedding is enabled for an agent — never the secret itself."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    agent_id: str = Field(..., min_length=1)
    enabled: bool
    rotated_at: datetime | None = None
    created_at: datetime | None = None
