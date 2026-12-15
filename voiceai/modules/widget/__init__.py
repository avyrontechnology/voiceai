"""Widget module: per-agent embed secrets + the public widget chat route (spec 0038 Phase E).

`MODULE` carries only the admin router — the public, non-credentialed
`public_router` is mounted directly by `app_factory.py` with its own CORS
policy (see that module's docstring) and is deliberately excluded from the
normal `ALL_MODULES` composition loop.
"""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.widget.constants import MODULE_NAME
from voiceai.modules.widget.controller import public_router, router
from voiceai.modules.widget.service import WidgetService

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/widget/RUNBOOK.md",
    max_lines=1200,
)

__all__ = ["MODULE", "WidgetService", "public_router"]
