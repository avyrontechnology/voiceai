"""Pure orchestration helpers: delegate-tool schema and prompt building (Feature 5).

No I/O, no clock, no imports beyond the module — deterministic and
unit-testable in isolation, mirroring `chat/static_methods.py`'s shape.
"""

from __future__ import annotations

from typing import Any

from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.models import AgentRoute

__all__ = ["build_delegate_tool_schema", "build_delegation_prompt_addendum", "route_description", "truncate_findings"]


def route_description(route: AgentRoute) -> str:
    """The description shown to the parent's LLM for one route.

    `routing_description_override` wins when set; otherwise a generic
    fallback naming the child agent (v1 has no agent-description lookup
    wired into this pure helper — the caller may pass a richer override).
    """
    if route.routing_description_override and route.routing_description_override.strip():
        return route.routing_description_override.strip()
    return f"Specialized agent ({route.child_agent_id})"


def build_delegate_tool_schema(routes: list[AgentRoute]) -> dict[str, Any]:
    """Build the `delegate_to_agent` OpenAI function-calling schema for one parent turn.

    Unlike Makunai's version, `target_agent_id` is a free-form string, not a
    static JSON-Schema `enum` of slugs — the *actual* access-control check
    (is this id one of the parent's own active routes?) happens at dispatch
    time in `SubAgentRunner.run`, not via schema validation; the schema here
    exists only to tell the model the tool exists and what shape to call it
    with. The available targets are instead listed in the system-prompt
    addendum (`build_delegation_prompt_addendum`), so the model still knows
    which ids are valid without a schema that has to be rebuilt in lockstep
    with the parent's route set on every turn.

    Args:
        routes: The parent agent's active routes (non-empty — callers only
            reach this when at least one route exists).

    Returns:
        One OpenAI-shaped function tool schema.
    """
    return {
        "type": "function",
        "function": {
            "name": C.DELEGATE_TOOL_NAME,
            "description": (
                "Delegate a task to a specialized sub-agent and get its findings back. "
                "Use this only for the specific sub-agents listed in your instructions — "
                "you cannot delegate to any other agent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    C.DELEGATE_ARG_TARGET: {
                        "type": "string",
                        "description": "The id of the sub-agent to delegate to, exactly as given in your instructions.",
                    },
                    C.DELEGATE_ARG_TASK: {
                        "type": "string",
                        "description": (
                            "A clear, self-contained instruction for the sub-agent, including any "
                            "relevant context from this conversation — it has no access to your history."
                        ),
                    },
                },
                "required": [C.DELEGATE_ARG_TARGET, C.DELEGATE_ARG_TASK],
                "additionalProperties": False,
            },
        },
    }


def build_delegation_prompt_addendum(routes: list[AgentRoute]) -> str:
    """Build the system-prompt text naming each route available to the parent's turn.

    Args:
        routes: The parent agent's active routes (non-empty).

    Returns:
        A prompt fragment, appended after the agent's own system text.
    """
    lines = [f"- **{route.child_agent_id}**: {route_description(route)}" for route in routes]
    return (
        "\n\n# SUB-AGENT DELEGATION\n"
        f"You have access to specialized sub-agents. You can delegate tasks to them "
        f"using the `{C.DELEGATE_TOOL_NAME}` tool.\n"
        "Available agents:\n" + "\n".join(lines)
    )


def truncate_findings(findings: str) -> str | None:
    """Shorten a sub-agent's answer to an audit-safe summary, or `None` when empty."""
    text = findings.strip()
    if not text:
        return None
    if len(text) <= C.FINDINGS_SUMMARY_MAX_CHARS:
        return text
    return text[: C.FINDINGS_SUMMARY_MAX_CHARS].rstrip() + "…"
