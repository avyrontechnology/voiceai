"""Chat's seam onto the tools module: tool refs -> LLM function schemas (spec 0038, Phase D).

Chat never resolves a `ToolDefinition` itself — it hands `tool_refs` here and
gets back ready-to-send OpenAI function-calling schemas. A ref that fails to
resolve (deleted/deprecated since the agent last saved) is skipped with a
warning rather than failing the turn — the model simply never sees it offered,
matching the no-oracle precedent used everywhere else in this module.
"""

from __future__ import annotations

import logging
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.modules.tools import ToolsService
from voiceai.modules.tools.errors import ToolError

__all__ = ["ChatToolsCatalog"]

logger: logging.Logger = get_logger("chat.adapters.tools")


class ChatToolsCatalog:
    """Build one turn's tool schemas from an agent's attached tool refs."""

    def __init__(self, tools_service: ToolsService) -> None:
        self._tools = tools_service

    async def schemas_for_refs(self, tool_refs: list[str]) -> list[dict[str, Any]]:
        """Resolve each ref into an OpenAI function-calling schema.

        Args:
            tool_refs: Canonical tool ids attached to the agent.

        Returns:
            `[{"type": "function", "function": {"name", "description", "parameters"}}, ...]`,
            one per ref that still resolves (deleted/deprecated refs are
            skipped, not failed).
        """
        schemas: list[dict[str, Any]] = []
        for tool_id in tool_refs:
            try:
                tool = await self._tools.get_tool(tool_id)
            except ToolError:
                logger.warning("chat tool ref unresolved, skipping tool_id=%s", tool_id)
                continue
            schemas.append(
                {
                    "type": "function",
                    "function": {"name": tool.tool_id, "description": tool.description, "parameters": tool.parameters},
                }
            )
        return schemas
