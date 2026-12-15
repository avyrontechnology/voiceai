"""Orchestration module: declared agent-to-agent delegation routes + bounded sub-agent runs (Feature 5).

Fully dark until `Environment.orchestration_enabled` is set AND the parent
agent has at least one active `AgentRoute` — see `chat/service.py`'s
`ChatOrchestrationPort` wiring for the two-gate check.
"""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.orchestration.constants import DELEGATE_TOOL_ID, MODULE_NAME
from voiceai.modules.orchestration.controller import router
from voiceai.modules.orchestration.service import OrchestrationService
from voiceai.modules.orchestration.static_methods import build_delegate_tool_schema, build_delegation_prompt_addendum

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/orchestration/RUNBOOK.md",
    max_lines=1700,
)

__all__ = [
    "MODULE",
    "DELEGATE_TOOL_ID",
    "OrchestrationService",
    "build_delegate_tool_schema",
    "build_delegation_prompt_addendum",
]
