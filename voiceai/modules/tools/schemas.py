"""Tools wire shapes: request bodies (spec 0029, slice 1; spec 0049 validation).

`kind` is typed with the `ToolKind` literal so an unknown kind fails FastAPI
request validation (the 422 envelope) instead of the row model raising outside
request validation — an opaque 500 before spec 0049. `to_definition` keeps a
backstop for payload/row drift: a residual `ValidationError` becomes the
module's `InvalidToolError` carrying field paths only, never pydantic text.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, ValidationError

from voiceai.modules.tools import constants as C
from voiceai.modules.tools.constants import BindingPolicy, CredentialType, ToolKind, TransportType
from voiceai.modules.tools.errors import InvalidToolError
from voiceai.modules.tools.helpers import validation_field_paths
from voiceai.modules.tools.models import ToolDefinition
from voiceai.modules.tools.static_methods import build_tool_id

__all__ = [
    "AuthorizeUrlPayload",
    "ConnectCredentialPayload",
    "CreateToolPayload",
    "DcrRegisterPayload",
    "LinkIntegrationPayload",
    "PolicyPayload",
    "TemplatePayload",
    "UpdateToolPayload",
]


class CreateToolPayload(BaseModel):
    """Body for `POST /tools` — everything except id/tenant (server-stamped)."""

    model_config = {"extra": "forbid"}

    kind: ToolKind = Field(default=C.TOOL_KIND_FUNCTION, description=C.KIND_FIELD_DESCRIPTION)
    name: str = Field(..., min_length=1)
    description: str = Field(default="")
    parameters: dict = Field(default_factory=dict)  # why: JSON-Schema contracts are free-form JSON
    url: str | None = Field(default=None)
    method: str = Field(default=C.DEFAULT_TOOL_METHOD)
    auth_ref: str | None = Field(default=None)
    credential_id: str | None = Field(
        default=None,
        description="A `PartnerCredential` id to attach as this tool's auth_ref "
        "(resolved server-side after a scoped existence check; wins over a "
        "raw `auth_ref` when both are given).",
    )
    timeout_s: int = Field(default=C.TOOL_TIMEOUT_S, ge=C.TOOL_TIMEOUT_MIN_S, le=C.TOOL_TIMEOUT_MAX_S)
    deprecated: bool = Field(default=False)

    def to_definition(self) -> ToolDefinition:
        """Render the payload as a storable row (tenant stamped by the service).

        Returns:
            The row, id built from `{kind}:{name}`.

        Raises:
            InvalidToolError: When the row model rejects a payload the request
                schema accepted (payload/row drift): HTTP 400 whose details carry
                the offending field paths only, never pydantic text (spec 0049).
        """
        try:
            return ToolDefinition(
                tool_id=build_tool_id(self.kind, self.name),
                kind=self.kind,
                name=self.name,
                description=self.description,
                parameters=dict(self.parameters),
                url=self.url,
                method=self.method,
                auth_ref=self.auth_ref,
                timeout_s=self.timeout_s,
                deprecated=self.deprecated,
            )
        except ValidationError as exc:
            raise InvalidToolError(
                C.DEFINITION_REJECTED_MESSAGE,
                details={C.DETAIL_KEY_FIELDS: validation_field_paths(exc)},
                cause=exc,
            ) from exc


class UpdateToolPayload(CreateToolPayload):
    """Body for `PUT /tools/{id}` — same shape, id comes from the path."""


class ConnectCredentialPayload(BaseModel):
    """Body for `POST /partner-credentials` — secret sealed on arrival.

    `binding` is optional at the schema so the service guard answers the
    single 422 (identifier details) instead of FastAPI text; the owner
    chain never rides the body (stamped from auth context).
    """

    model_config = {"extra": "forbid"}

    provider: str = Field(..., min_length=1)
    credential_type: CredentialType = Field(default=C.CREDENTIAL_TYPE_API_KEY)
    binding: str | None = Field(default=None)
    secret: str = Field(default="")
    auth_config: dict = Field(default_factory=dict)  # why: placement is free-form non-secret JSON
    expires_at: datetime | None = Field(default=None)


class LinkIntegrationPayload(BaseModel):
    """Body for `POST /partner-integrations` — non-secret config only."""

    model_config = {"extra": "forbid"}

    provider: str = Field(..., min_length=1)
    agent_id: str = Field(..., min_length=1)
    config: dict = Field(default_factory=dict)  # why: provider runtime options are free-form JSON


class DcrRegisterPayload(BaseModel):
    """Body for `POST /integrations/dcr-register` — issuer + partner name + binding."""

    model_config = {"extra": "forbid"}

    issuer_url: str = Field(..., min_length=1)
    provider: str = Field(..., min_length=1)
    binding: str | None = Field(default=None)


class PolicyPayload(BaseModel):
    """Body for `POST /org-policies` — the rule; the org rides the scope (never the body)."""

    model_config = {"extra": "forbid"}

    binding_policy: BindingPolicy
    reason: str = Field(default="")


class AuthorizeUrlPayload(BaseModel):
    """Body for `POST /oauth/authorize-url` — what the login needs.

    The one-click flow sends only `provider` (+ `scope`): endpoints and
    client credentials resolve server-side from the vault DCR record, so
    no human ever handles them. Explicit values still win when given
    (manual setups without a DCR record).
    """

    model_config = {"extra": "forbid"}

    provider: str = Field(..., min_length=1)
    authorization_endpoint: str | None = Field(default=None)
    token_endpoint: str | None = Field(default=None)
    client_id: str | None = Field(default=None)
    client_secret: str | None = Field(default=None)
    scope: str = Field(default="")
    binding: str | None = Field(default=None)


class TemplatePayload(BaseModel):
    """Body for `POST /integration-templates` — tenant override, id = provider.

    Visibility is forced to partner-private server-side (the payload cannot
    ask for global); `allowed_bindings=None` falls back to the most
    restrictive model default.
    """

    model_config = {"extra": "forbid"}

    provider: str = Field(..., min_length=1)
    credential_type: CredentialType = Field(default=C.CREDENTIAL_TYPE_API_KEY)
    transport: TransportType = Field(default=C.TRANSPORT_HTTP)
    tools_template: list[dict] = Field(default_factory=list)  # why: curated tool shapes are free-form JSON
    oauth_config: dict = Field(default_factory=dict)  # why: DCR discovery options are free-form JSON
    client_config: dict = Field(default_factory=dict)  # why: client defaults are free-form JSON
    allowed_bindings: list[str] | None = Field(default=None)
    suggested_binding: str | None = Field(default=None)
