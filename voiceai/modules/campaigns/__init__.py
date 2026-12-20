"""Campaigns v2 module (spec 0084): sharded, exactly-once outbound campaigns behind a per-partner flag."""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.campaigns.constants import MODULE_NAME
from voiceai.modules.campaigns.controller import router
from voiceai.modules.campaigns.service import CampaignsService

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/campaigns/RUNBOOK.md",
    max_lines=6800,
)

__all__ = ["MODULE", "CampaignsService"]
