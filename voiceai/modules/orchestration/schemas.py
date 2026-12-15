"""Orchestration wire shapes (Feature 5)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["AgentRouteView"]


class AgentRouteView(BaseModel):
    """One declared route, as returned to an admin caller."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    route_id: str = Field(..., min_length=1)
    parent_agent_id: str = Field(..., min_length=1)
    child_agent_id: str = Field(..., min_length=1)
    routing_description_override: str | None = None
    is_active: bool
    priority: int
    created_at: datetime
