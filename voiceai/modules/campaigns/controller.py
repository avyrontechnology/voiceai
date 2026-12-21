"""HTTP surface for campaigns: wiring only (AGENTS.md rule 1f).

No deferred annotations: dependency_injector's @inject needs live annotation objects.
"""

from typing import Annotated, Any

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from voiceai.common.constants import HTTP_CREATED
from voiceai.common.errors import AppError
from voiceai.common.responses import error_response, success_response
from voiceai.core.container import VoiceAIContainer
from voiceai.modules.auth import SESSION_COOKIE, AuthService, Principal, ensure_permitted, request_principal
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.schemas import CampaignCreate, DncBody, LeadListImport
from voiceai.modules.campaigns.service import CampaignsService

__all__ = ["router"]

router = APIRouter(tags=[C.CAMPAIGNS_TAG])

ServiceDep = Annotated[CampaignsService, Depends(Provide[VoiceAIContainer.campaigns_service])]
AuthServiceDep = Annotated[AuthService, Depends(Provide[VoiceAIContainer.auth_service])]
LeadListsDep = Annotated[Any, Depends(Provide[VoiceAIContainer.lead_lists_service])]


async def _require_scope(request: Request, auth: AuthService, scope: str) -> Principal:
    """Gate the caller on a scope; the principal's tenant is the only tenant ever used."""
    principal = request_principal(request) or await auth.authenticate(
        request.cookies.get(SESSION_COOKIE), request.headers.get(C.AUTHORIZATION_HEADER, "")
    )
    ensure_permitted(principal.has_scope(scope), C.SCOPE_REQUIRED_TEMPLATE.format(scope=scope))
    return principal


@router.post(C.CAMPAIGNS_PATH, status_code=HTTP_CREATED)
@inject
async def create_campaign(
    body: CampaignCreate, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Create a draft campaign (`platform:write`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.create(body, p.tenant_id, p.user_id), status_code=HTTP_CREATED)
    except AppError as exc:
        return error_response(exc)


@router.get(C.CAMPAIGNS_PATH)
@inject
async def list_campaigns(request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """List this tenant's campaigns (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.list_campaigns(p.tenant_id))
    except AppError as exc:
        return error_response(exc)


@router.get(C.DNC_PATH)
@inject
async def dnc_list(
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    after: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> JSONResponse:
    """One page of this tenant's do-not-call list (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.dnc_list(p.tenant_id, after, limit))
    except AppError as exc:
        return error_response(exc)


@router.get(C.REPORT_PATH)
@inject
async def campaign_report(
    campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Honest report for one campaign (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.report(campaign_id, p.tenant_id))
    except AppError as exc:
        return error_response(exc)


@router.get(C.TIMELINE_PATH)
@inject
async def recipient_timeline(
    campaign_id: str, recipient_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """One recipient's attempts, outcomes, billing and recording link (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.timeline(campaign_id, recipient_id, p.tenant_id))
    except AppError as exc:
        return error_response(exc)


@router.get(C.CAMPAIGN_ITEM_PATH)
@inject
async def read_campaign(campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """Read one campaign (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.get(campaign_id, p.tenant_id))
    except AppError as exc:
        return error_response(exc)


@router.post(C.UPLOADS_PATH, status_code=HTTP_CREATED)
@inject
async def start_upload(campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """Open a resumable recipient upload (`platform:write`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        view = await service.start_upload(campaign_id, p.tenant_id)
        return success_response(view.model_dump(), status_code=HTTP_CREATED)
    except AppError as exc:
        return error_response(exc)


@router.put(C.UPLOAD_ITEM_PATH)
@inject
async def append_chunk(
    campaign_id: str,
    upload_id: str,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Append raw CSV bytes at `offset` (`platform:write`); replays of an applied offset are no-ops."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        data = await request.body()
        return success_response(
            (await service.append_chunk(campaign_id, upload_id, offset, data, p.tenant_id)).model_dump()
        )
    except AppError as exc:
        return error_response(exc)


@router.post(C.UPLOAD_COMPLETE_PATH)
@inject
async def complete_upload(
    campaign_id: str, upload_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Finish an upload (`platform:write`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response((await service.complete_upload(campaign_id, upload_id, p.tenant_id)).model_dump())
    except AppError as exc:
        return error_response(exc)


@router.post(C.IMPORT_LEAD_LISTS_PATH)
@inject
async def import_lead_lists(
    campaign_id: str,
    body: LeadListImport,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    lead_lists: LeadListsDep,
) -> JSONResponse:
    """Copy the caller's saved lead lists into a campaign's recipients (`platform:write`, spec 0091)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        await service.get(campaign_id, p.tenant_id)  # 404 / flag gate before any lead is read
        entries = await lead_lists.materialize_entries(body.lead_list_ids)
        return success_response((await service.import_leads(campaign_id, entries, body, p.tenant_id)).model_dump())
    except AppError as exc:
        return error_response(exc)


@router.get(C.RECIPIENTS_PATH)
@inject
async def list_recipients(
    campaign_id: str,
    request: Request,
    auth: AuthServiceDep,
    service: ServiceDep,
    status: str | None = None,
    after: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> JSONResponse:
    """Cursor page of recipients (`platform:read`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_READ)
    try:
        return success_response(await service.list_recipients(campaign_id, p.tenant_id, status, after, limit))
    except AppError as exc:
        return error_response(exc)


@router.post(C.DNC_PATH)
@inject
async def dnc_add(body: DncBody, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """Add numbers to this tenant's do-not-call list (`platform:write`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.dnc_add(p.tenant_id, p.user_id, body.phones))
    except AppError as exc:
        return error_response(exc)


@router.post(C.DNC_PATH + "/remove")
@inject
async def dnc_remove(body: DncBody, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """Remove numbers from this tenant's do-not-call list (`platform:write`)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.dnc_remove(p.tenant_id, body.phones))
    except AppError as exc:
        return error_response(exc)


@router.post(C.ARCHIVE_PATH)
@inject
async def archive_campaign(
    campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Hide a draft, completed or stopped campaign from the main list (`platform:write`, spec 0094)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.set_archived(campaign_id, True, p.tenant_id, p.user_id))
    except AppError as exc:
        return error_response(exc)


@router.post(C.UNARCHIVE_PATH)
@inject
async def unarchive_campaign(
    campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Restore an archived campaign to the main list (`platform:write`, spec 0094)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.set_archived(campaign_id, False, p.tenant_id, p.user_id))
    except AppError as exc:
        return error_response(exc)


@router.post(C.RETRY_FAILED_PATH, status_code=HTTP_CREATED)
@inject
async def retry_failed(campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep) -> JSONResponse:
    """New draft campaign holding this one's failed recipients (`platform:write`, spec 0093)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(
            await service.retry_failed(campaign_id, p.tenant_id, p.user_id), status_code=HTTP_CREATED
        )
    except AppError as exc:
        return error_response(exc)


@router.delete(C.CAMPAIGN_ITEM_PATH)
@inject
async def delete_campaign(
    campaign_id: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """Soft delete a draft, completed or stopped campaign (`platform:write`, spec 0093)."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.delete(campaign_id, p.tenant_id, p.user_id))
    except AppError as exc:
        return error_response(exc)


@router.post(C.ACTION_PATH)
@inject
async def campaign_action(
    campaign_id: str, action: str, request: Request, auth: AuthServiceDep, service: ServiceDep
) -> JSONResponse:
    """start|pause|resume|stop (`platform:write`); illegal transitions answer 409."""
    p = await _require_scope(request, auth, C.SCOPE_PLATFORM_WRITE)
    try:
        return success_response(await service.act(campaign_id, action, p.tenant_id, p.user_id))
    except AppError as exc:
        return error_response(exc)


@router.post(C.OUTCOMES_PATH)
@inject
async def receive_outcome(request: Request, service: ServiceDep) -> JSONResponse:
    """Talko `call.completed` webhook. Authenticated by HMAC only (no session); body is the signed raw bytes."""
    body = await request.body()
    try:
        return success_response(
            await service.receive_outcome(
                body, request.headers.get(C.SIGNATURE_HEADER, ""), request.headers.get(C.EVENT_ID_HEADER)
            )
        )
    except AppError as exc:
        return error_response(exc)
