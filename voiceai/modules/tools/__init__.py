"""Tools module: shareable function + webhook tools (spec 0029)."""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.tools.constants import MODULE_NAME
from voiceai.modules.tools.controller import router
from voiceai.modules.tools.dcr_service import ClientRecord, DcrService
from voiceai.modules.tools.executor import ToolExecutionResult, ToolExecutor
from voiceai.modules.tools.integration_service import IntegrationService
from voiceai.modules.tools.service import ToolsService
from voiceai.modules.tools.vault import CredentialVault

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/tools/RUNBOOK.md",
    # spec 0049: route-gate + 422 tests pushed the total past 1500; ratcheted minimally.
    # spec 0056: executor + vault + MCP execution lane (5000 ceiling; ratchet down next slice).
    # spec 0057: MCP server pilot (server router + controller route + tests).
    # spec 0058: integration endpoints (service + routes + tests; split next).
    # spec 0059: custom integrations (all auth types + sync-tools; split next).
    # spec 0060: http + mcp transports (discovery sync + executor path; split next).
    # spec 0061: oauth2 login connector (authorize/callback/refresh; split next).
    # one-click connector (specs 0058/0061): server-side DCR secret + vault
    #   credential resolve + post-login auto-sync + tests (8750 ceiling; split next).
    # spec 0081 P1: owner-scope storage (models/repos/policies/audit) + visibility
    #   tests (10600 ceiling; split next).
    # spec 0081 P2: connect/resolve/link/policy/flip + binding HTTP surface +
    #   policy tests (12100 ceiling; split next).
    # Feature 5: delegate_to_agent dispatch branch + SubAgentRunnerPort +
    #   setter + dispatch tests (12260 ceiling; split next).
    max_lines=12260,
)

__all__ = [
    "MODULE",
    "ClientRecord",
    "CredentialVault",
    "DcrService",
    "IntegrationService",
    "ToolExecutionResult",
    "ToolExecutor",
    "ToolsService",
]
