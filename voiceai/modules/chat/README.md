# chat README

Text-in/text-out, tool-calling conversations for chat-channel agents (spec
0038, Phase D). Per-agent histories persist tenant-scoped (`chat_sessions`);
the streaming LLM runner (`ChatStreamPort`) is injected, as are the tool
schema catalog (`ChatToolsCatalogPort`) and the guarded tool executor
(`ChatToolExecutorPort` — the same allowlisted, audit-logged path the tools
module's MCP route uses). A turn loops through the model, streaming tokens
and executing any requested tool calls, until the model answers with plain
text or the loop budget (`MAX_TOOL_LOOP_ITERATIONS`) runs out.
