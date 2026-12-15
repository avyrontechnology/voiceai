"""Chat module: HTTP SSE text conversations over persisted per-agent history (spec 0038).

``__all__`` here is the ONLY surface other code may import from this package; the
layer-contract test enforces that mechanically (AGENTS.md §3.1). `SSE_MEDIA_TYPE`,
`SESSION_ID_HEADER`, `sse_reply_frames`, and `PostChatBody` exist here specifically
so `widget/controller.py` (spec 0038 Phase E) can render the exact same SSE
contract for the public widget chat route without duplicating it.

`build_system_text`/`extract_chat_model`/`extract_tool_refs` are re-exported for
`orchestration/sub_agent_runner.py` (Feature 5): a delegated sub-agent run builds
its one-off LLM turn from the target agent's raw config the identical way a chat
turn does — reusing these rather than forking a second copy of the same
agent-config-reading logic.
"""

from __future__ import annotations

from voiceai.modules import ModuleDef
from voiceai.modules.chat.constants import MODULE_NAME, SESSION_ID_HEADER, SSE_MEDIA_TYPE
from voiceai.modules.chat.controller import router
from voiceai.modules.chat.helpers import sse_reply_frames
from voiceai.modules.chat.schemas import PostChatBody
from voiceai.modules.chat.service import ChatService
from voiceai.modules.chat.static_methods import build_system_text, extract_chat_model, extract_tool_refs

MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-platform",
    slack_channel="#squad-platform",
    runbook_path="voiceai/modules/chat/RUNBOOK.md",
    max_lines=2630,  # Feature 5: ChatOrchestrationPort + delegate-tool wiring + tests landed; ratchets down after.
)

__all__ = [
    "MODULE",
    "ChatService",
    "PostChatBody",
    "SESSION_ID_HEADER",
    "SSE_MEDIA_TYPE",
    "build_system_text",
    "extract_chat_model",
    "extract_tool_refs",
    "sse_reply_frames",
]
