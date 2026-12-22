"""HTTP surface for the lead_lists module: wiring only, no logic (AGENTS.md rule 1f).

Every route is scope-gated (`platform:read` for reads, `platform:write` for
writes) through the `modules/tools/controller.py` `_require_scope` precedent
— middleware-stashed principal first, one store trip. The CSV upload is the
one non-pydantic body in this codebase: multipart `file` + a `field_mapping`
form field carrying JSON text, decoded and parsed here (wiring), validated
by the service (business rules).

Deliberately no ``from __future__ import annotations``: dependency_injector's
``@inject`` resolves ``Annotated[X, Depends(Provide[...])]`` markers via
``inspect.signature`` on the *live* annotation objects — with deferred
(string) annotations it finds none, silently leaves every route unpatched,
and the dependency comes through as the raw ``Provide`` marker at
request time (spec 0038 Phase E: caught wiring `widget`, fixed here too).
"""

import json
from typing import Annotated, get_args

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from voiceai.common.constants import CONTAINER_STATE_ATTR, HTTP_CREATED
from voiceai.common.errors import AppError
from voiceai.common.pagination import PaginationParams
from voiceai.common.responses import error_response, paginated_response, success_response
from voiceai.core.container import VoiceAIContainer
from voiceai.modules.auth import SESSION_COOKIE, AuthService, Principal, ensure_permitted, request_principal
from voiceai.modules.lead_lists import constants as C
from voiceai.modules.lead_lists.errors import LeadListInvalidError
from voiceai.modules.lead_lists.helpers import wire_lead, wire_lead_list, wire_lead_list_list, wire_lead_page
from voiceai.modules.lead_lists.schemas import LeadCreate, LeadUpdate
from voiceai.modules.lead_lists.service import LeadListsService

__all__ = ["router"]

router = APIRouter(tags=[C.LEAD_LISTS_TAG])

ServiceDep = Annotated[LeadListsService, Depends(Provide[VoiceAIContainer.lead_lists_service])]
AuthServiceDep = Annotated[AuthService, Depends(Provide[VoiceAIContainer.auth_service])]

_DUPLICATE_OPTIONS = frozenset(get_args(C.DuplicateOption))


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


def _decode_field_mapping(raw: str) -> dict[str, str]:
    """Parse the multipart `field_mapping` form field into a column->target dict.

    Raises:
        LeadListInvalidError: Not JSON, or not an object of string->string pairs.
    """
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LeadListInvalidError(C.FIELD_MAPPING_INVALID_MESSAGE) from exc
    if not isinstance(parsed, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in parsed.items()
    ):
        raise LeadListInvalidError(C.FIELD_MAPPING_INVALID_MESSAGE)
    return parsed


@router.post(C.LEAD_LIST_CSV_PATH, status_code=HTTP_CREATED)
async def create_lead_list_from_csv(
    request: Request,
    name: Annotated[str, Form(min_length=1)],
    field_mapping: Annotated[str, Form(description="JSON object of CSV column -> target ('phone', 'name', ...).")],
    file: UploadFile = File(...),
    duplicate_option: Annotated[str, Form()] = "skip",
) -> JSONResponse:
    """Upload one CSV as a new lead list (`platform:write`).

    Resolves `auth`/`service` off the container directly rather than via
    `Depends(Provide[...])`/`@inject`: this file no longer defers annotations
    (see the module docstring — that was the real bug behind the `Provide`
    sentinel reaching other routes), but a `Form`/`File`-only body still
    needs this route built by hand regardless, since FastAPI requires every
    parameter to be a `Form`/`File`/`Request` when any one of them is, and
    `Depends(...)` doesn't fit that set.
    """
    container: VoiceAIContainer = getattr(request.app.state, CONTAINER_STATE_ATTR)
    auth: AuthService = container.auth_service()
    service: LeadListsService = container.lead_lists_service()
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        mapping = _decode_field_mapping(field_mapping)
        if duplicate_option not in _DUPLICATE_OPTIONS:
            raise LeadListInvalidError(
                C.DUPLICATE_OPTION_INVALID_MESSAGE, details={"duplicate_option": duplicate_option}
            )
        raw = await file.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LeadListInvalidError(C.CSV_DECODE_FAILED_MESSAGE) from exc
        created = await service.create_from_csv(name, text, mapping, duplicate_option, principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(wire_lead_list(created), status_code=HTTP_CREATED)


@router.get(C.LEAD_LISTS_PATH)
@inject
async def list_lead_lists(request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """List this tenant's lead lists, oldest first (`platform:read`)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    return success_response(wire_lead_list_list(await service.list_lead_lists()))


@router.get(C.LEAD_LIST_ITEM_PATH)
@inject
async def read_lead_list(
    lead_list_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Resolve one lead list by natural key (`platform:read`)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        lead_list = await service.get_lead_list(lead_list_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(wire_lead_list(lead_list))


@router.delete(C.LEAD_LIST_ITEM_PATH)
@inject
async def delete_lead_list(
    lead_list_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Soft-delete one lead list and its leads (`platform:write`)."""
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        await service.delete_lead_list(lead_list_id, principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response({C.STATE_KEY: C.STATE_DELETED})


@router.post(C.LEAD_LIST_LEADS_PATH, status_code=HTTP_CREATED)
@inject
async def add_lead(
    lead_list_id: str, body: LeadCreate, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Add one lead to a list by hand (`platform:write`, spec 0095)."""
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        lead = await service.add_lead(lead_list_id, body, principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(wire_lead(lead), status_code=HTTP_CREATED)


@router.patch(C.LEAD_ITEM_PATH)
@inject
async def update_lead(
    lead_list_id: str, lead_id: str, body: LeadUpdate, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Edit one lead's phone, name and custom fields (`platform:write`, spec 0095)."""
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        lead = await service.update_lead(lead_list_id, lead_id, body, principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response(wire_lead(lead))


@router.delete(C.LEAD_ITEM_PATH)
@inject
async def delete_lead(
    lead_list_id: str, lead_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Soft-delete one lead (`platform:write`, spec 0095)."""
    principal = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        await service.delete_lead(lead_list_id, lead_id, principal.user_id)
    except AppError as exc:
        return error_response(exc)
    return success_response({C.STATE_KEY: C.STATE_DELETED})


@router.get(C.LEAD_LIST_LEADS_PATH)
@inject
async def list_leads(
    lead_list_id: str,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    page: Annotated[int, Query(ge=1, description="Page number.")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Rows per page.")] = 20,
) -> JSONResponse:
    """Page one lead list's leads, oldest first (`platform:read`)."""
    await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    params = PaginationParams(page=page, page_size=page_size)
    try:
        leads_page = await service.list_leads(lead_list_id, params)
    except AppError as exc:
        return error_response(exc)
    return paginated_response(wire_lead_page(leads_page))
