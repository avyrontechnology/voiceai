"""Lead_lists module: CSV-sourced campaign audiences materialized into dial batches (Feature 1)."""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.lead_lists.constants import MODULE_NAME
from voiceai.modules.lead_lists.controller import router
from voiceai.modules.lead_lists.service import LeadListsService

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/lead_lists/RUNBOOK.md",
    max_lines=1500,
)

__all__ = ["MODULE", "LeadListsService"]
