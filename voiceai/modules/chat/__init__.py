"""Chat module: HTTP SSE text conversations over persisted per-agent history (spec 0038).

``__all__`` here is the ONLY surface other code may import from this package; the
layer-contract test enforces that mechanically (AGENTS.md §3.1). `SSE_MEDIA_TYPE`,
`SESSION_ID_HEADER`, `sse_reply_frames`, and `PostChatBody` exist here specifically
so `widget/controller.py` (spec 0038 Phase E) can render the exact same SSE
contract for the public widget chat route without duplicating it.
"""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.chat.constants import MODULE_NAME, SESSION_ID_HEADER, SSE_MEDIA_TYPE
from voiceai.modules.chat.controller import router
from voiceai.modules.chat.helpers import sse_reply_frames
from voiceai.modules.chat.schemas import PostChatBody
from voiceai.modules.chat.service import ChatService

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/chat/RUNBOOK.md",
    max_lines=2560,  # spec 0038 Phase D: tool-calling loop + real SSE streaming landed; ratchets down after.
)

__all__ = [
    "MODULE",
    "ChatService",
    "PostChatBody",
    "SESSION_ID_HEADER",
    "SSE_MEDIA_TYPE",
    "sse_reply_frames",
]
