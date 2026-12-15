"""HTTP surface for the widget module: wiring only, no logic (AGENTS.md rule 1f).

Two distinct trust boundaries, two routers (spec 0038 Phase E):

* `router` — admin issue/rotate/revoke/status, scope-gated like every other
  module (`platform:read`/`platform:write`, the `lead_lists`/`tools`
  precedent). Mounted the normal module way; rides the main app's credentialed
  CORS untouched.
* `public_router` — `POST /chat/{agent_id}` under `WIDGET_PUBLIC_PATH_PREFIX`.
  No cookie, no `Authorization` header, no console principal: it
  authenticates on the `x-widget-secret` header alone and is mounted
  separately in `app_factory.py` with its own non-credentialed CORS policy.
  It deliberately has no history-list counterpart — a public, anonymous
  caller must never be able to enumerate every session an agent has held.

Deliberately no ``from __future__ import annotations``: dependency_injector's
``@inject`` resolves ``Annotated[X, Depends(Provide[...])]`` markers via
``inspect.signature`` on the *live* annotation objects — with deferred
(string) annotations it finds none, silently leaves every route unpatched,
and the dependency comes through as the raw ``Provide`` marker at request
time (`lead_lists/controller.py` carried the same bug; fixed there too).
"""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from starlette.responses import Response

from voiceai.common.constants import CONTAINER_STATE_ATTR, HTTP_CREATED, REQUEST_ID_HEADER
from voiceai.common.errors import AppError
from voiceai.common.responses import error_response, success_response
from voiceai.common.tenancy import TenantContext, bind_tenant
from voiceai.core.container import VoiceAIContainer
from voiceai.modules.auth import SESSION_COOKIE, AuthService, Principal, ensure_permitted, request_principal
from voiceai.modules.chat import SESSION_ID_HEADER, SSE_MEDIA_TYPE, PostChatBody, sse_reply_frames
from voiceai.modules.widget import constants as C
from voiceai.modules.widget.errors import WidgetUnauthorizedError
from voiceai.modules.widget.schemas import WidgetSecretIssuedView, WidgetStatusView
from voiceai.modules.widget.service import WidgetService
from voiceai.modules.widget.static_methods import render_iframe_snippet, render_react_snippet

__all__ = ["public_router", "router"]

router = APIRouter(tags=[C.WIDGET_TAG])
public_router = APIRouter(tags=[f"{C.WIDGET_TAG}-public"])

ServiceDep = Annotated[WidgetService, Depends(Provide[VoiceAIContainer.widget_service])]
AuthServiceDep = Annotated[AuthService, Depends(Provide[VoiceAIContainer.auth_service])]


async def _require_scope(request: Request, auth: AuthService, scope: str) -> Principal:
    """Gate the caller on a scope, preferring the middleware-stashed principal (one store trip).

    Raises:
        InvalidCredentialsError: When no credential resolves (401 envelope).
        ForbiddenError: When the principal lacks `scope` (403 envelope).
    """
    principal = request_principal(request) or await auth.authenticate(
        request.cookies.get(SESSION_COOKIE), request.headers.get(C.AUTHORIZATION_HEADER, "")
    )
    ensure_permitted(principal.has_scope(scope), C.SCOPE_REQUIRED_TEMPLATE.format(scope=scope))
    return principal


def _embed_base_url(request: Request) -> str:
    """Resolve the frontend origin the embed snippet should point at.

    Falls back to this API's own origin, which is wrong in most real
    deployments (the frontend and this API are different origins) — an
    operator copying the snippet verbatim would need to fix the host by
    hand until a configured override lands; flagged here rather than hidden.
    """
    container = getattr(request.app.state, CONTAINER_STATE_ATTR)
    configured = container.environment().widget_embed_base_url
    return configured or str(request.base_url).rstrip("/")


def _issued_view(agent_id: str, plaintext: str, base_url: str) -> dict[str, object]:
    """Shape a freshly issued/rotated secret plus its ready-to-paste snippets."""
    return WidgetSecretIssuedView(
        agent_id=agent_id,
        secret=plaintext,
        iframe_snippet=render_iframe_snippet(agent_id, plaintext, base_url),
        react_snippet=render_react_snippet(agent_id, plaintext, base_url),
    ).model_dump(mode="json")


@router.post(C.WIDGET_SECRET_PATH, status_code=HTTP_CREATED)
@inject
async def issue_widget_secret(agent_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> Response:
    """Mint a new embed secret for `agent_id` (400 if one already exists — rotate instead)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        _row, plaintext = await service.issue_secret(agent_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(_issued_view(agent_id, plaintext, _embed_base_url(request)), status_code=HTTP_CREATED)


@router.post(C.WIDGET_SECRET_ROTATE_PATH)
@inject
async def rotate_widget_secret(agent_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> Response:
    """Rotate `agent_id`'s embed secret (404 if none exists yet)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        _row, plaintext = await service.rotate_secret(agent_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(_issued_view(agent_id, plaintext, _embed_base_url(request)))


@router.delete(C.WIDGET_SECRET_PATH)
@inject
async def revoke_widget_secret(agent_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> Response:
    """Disable `agent_id`'s embed entirely (404 if none exists)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        await service.revoke_secret(agent_id)
    except AppError as exc:
        return error_response(exc)
    return success_response({"agent_id": agent_id, "revoked": True})


@router.get(C.WIDGET_SECRET_PATH)
@inject
async def get_widget_status(agent_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> Response:
    """Report whether `agent_id` has embedding enabled (never the secret itself)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    row = await service.get_status(agent_id)
    return success_response(
        WidgetStatusView(
            agent_id=agent_id,
            enabled=row is not None,
            rotated_at=row.rotated_at if row else None,
            created_at=row.created_at if row else None,
        ).model_dump(mode="json")
    )


@public_router.post(C.WIDGET_PUBLIC_CHAT_PATH)
@inject
async def post_widget_chat(
    agent_id: str,
    payload: PostChatBody,
    request: Request,
    service: ServiceDep,
    x_widget_secret: Annotated[str | None, Header(alias=C.WIDGET_SECRET_HEADER)] = None,
) -> Response:
    """Post one chat turn authenticated by a widget secret — no cookie, no console principal.

    The secret alone resolves `(agent_id, tenant_id)`; the path's `agent_id`
    must match the secret's own agent (confused-deputy guard — a secret
    minted for agent A can never chat as agent B). `ChatService` is pulled
    off the container and constructed only after the tenant resolves (never
    through the normal `Depends(Provide[...])` DI, which would build it
    under whatever tenant the request arrived with — anonymous/system here).
    """
    resolved = await service.authenticate(x_widget_secret)
    if resolved is None or resolved[0] != agent_id:
        return error_response(WidgetUnauthorizedError(C.SECRET_INVALID_MESSAGE))
    _resolved_agent_id, tenant_id = resolved
    container = getattr(request.app.state, CONTAINER_STATE_ATTR)
    request_id = request.headers.get(REQUEST_ID_HEADER, "")
    with bind_tenant(TenantContext(tenant_id=tenant_id, request_id=request_id)):
        chat_service = container.chat_service()
        try:
            session_id, events = await chat_service.post_message(
                session_id=payload.session_id,
                agent_id=agent_id,
                tenant_id=tenant_id,
                user_id=None,
                email=None,
                content=payload.message,
            )
        except AppError as exc:
            return error_response(exc)
    return StreamingResponse(
        sse_reply_frames(events),
        media_type=SSE_MEDIA_TYPE,
        headers={SESSION_ID_HEADER: session_id},
    )
