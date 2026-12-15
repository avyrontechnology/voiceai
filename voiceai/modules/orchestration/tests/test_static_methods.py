"""Pure orchestration helpers: no I/O, deterministic (AGENTS.md rule 1g)."""

from __future__ import annotations

from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.models import AgentRoute
from voiceai.modules.orchestration.static_methods import (
    build_delegate_tool_schema,
    build_delegation_prompt_addendum,
    route_description,
    truncate_findings,
)


def _route(child_agent_id: str = "child-1", override: str | None = None) -> AgentRoute:
    return AgentRoute(
        route_id="route_1",
        parent_agent_id="parent-1",
        child_agent_id=child_agent_id,
        routing_description_override=override,
    )


def test_route_description_uses_the_override_when_set() -> None:
    assert route_description(_route(override="billing specialist")) == "billing specialist"


def test_route_description_falls_back_to_a_generic_label() -> None:
    assert route_description(_route(child_agent_id="child-9")) == "Specialized agent (child-9)"


def test_route_description_treats_a_blank_override_as_unset() -> None:
    assert route_description(_route(override="   ")) == "Specialized agent (child-1)"


def test_build_delegate_tool_schema_names_the_fixed_argument_shape() -> None:
    schema = build_delegate_tool_schema([_route()])
    assert schema["function"]["name"] == C.DELEGATE_TOOL_NAME
    params = schema["function"]["parameters"]
    assert set(params["required"]) == {C.DELEGATE_ARG_TARGET, C.DELEGATE_ARG_TASK}
    assert params["additionalProperties"] is False


def test_build_delegation_prompt_addendum_lists_every_route() -> None:
    addendum = build_delegation_prompt_addendum([_route(child_agent_id="billing"), _route(child_agent_id="support")])
    assert "billing" in addendum
    assert "support" in addendum
    assert C.DELEGATE_TOOL_NAME in addendum


def test_truncate_findings_passes_short_text_through() -> None:
    assert truncate_findings("short answer") == "short answer"


def test_truncate_findings_returns_none_for_blank_text() -> None:
    assert truncate_findings("   ") is None


def test_truncate_findings_bounds_long_text() -> None:
    long_text = "x" * (C.FINDINGS_SUMMARY_MAX_CHARS + 50)
    truncated = truncate_findings(long_text)
    assert truncated is not None
    assert len(truncated) <= C.FINDINGS_SUMMARY_MAX_CHARS + 1  # +1 for the trailing ellipsis char
    assert truncated.endswith("…")
