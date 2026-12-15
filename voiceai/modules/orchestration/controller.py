"""HTTP surface for the orchestration module: wiring only, no logic (AGENTS.md rule 1f).

Every route is scope-gated (`platform:read` for reads, `platform:write` for
writes) through the `modules/tools/controller.py` `_require_scope` precedent
— middleware-stashed principal first, one store trip.

Deliberately no ``from __future__ import annotations``: dependency_injector's
``@inject`` resolves ``Annotated[X, Depends(Provide[...])]`` markers via
``inspect.signature`` on the *live* annotation objects — with deferred
(string) annotations it finds none, silently leaves every route unpatched,
and the dependency comes through as the raw ``Provide`` marker at request
time (spec 0038 Phase E caught this wiring `widget`/`lead_lists`; same fix
applies here).
"""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from voiceai.common.constants import HTTP_CREATED
from voiceai.common.errors import AppError
from voiceai.common.responses import error_response, success_response
from voiceai.core.container import VoiceAIContainer
from voiceai.modules.auth import SESSION_COOKIE, AuthService, Principal, ensure_permitted, request_principal
from voiceai.modules.orchestration import constants as C
from voiceai.modules.orchestration.helpers import wire_route, wire_route_list
from voiceai.modules.orchestration.service import OrchestrationService

__all__ = ["router"]

router = APIRouter(tags=[C.ORCHESTRATION_TAG])

ServiceDep = Annotated[OrchestrationService, Depends(Provide[VoiceAIContainer.orchestration_service])]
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


@router.post(C.AGENT_ROUTES_PATH, status_code=HTTP_CREATED)
@inject
async def create_route(
    agent_id: str,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    child_agent_id: Annotated[str, Body(min_length=1)],
    routing_description: Annotated[str | None, Body()] = None,
) -> JSONResponse:
    """Declare a new delegation route from `agent_id` to `child_agent_id` (`platform:write`)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        created = await service.create_route(agent_id, child_agent_id, routing_description)
    except AppError as exc:
        return error_response(exc)
    return success_response(wire_route(created), status_code=HTTP_CREATED)


@router.get(C.AGENT_ROUTES_PATH)
@inject
async def list_routes(agent_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """List every route declared for `agent_id`, oldest first (`platform:read`)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    return success_response(wire_route_list(await service.list_routes(agent_id)))


@router.delete(C.AGENT_ROUTE_ITEM_PATH)
@inject
async def delete_route(
    agent_id: str,
    route_id: str,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
) -> JSONResponse:
    """Soft-delete one route owned by `agent_id` (`platform:write`)."""
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        await service.delete_route(agent_id, route_id, user_id=principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response({C.STATE_KEY: C.STATE_DELETED})
