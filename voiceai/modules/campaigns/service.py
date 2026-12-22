"""Campaigns runtime: lifecycle, resumable recipient upload, listing (spec 0084). No HTTP types."""

from __future__ import annotations

import json
import logging
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.cap import cap_zone, local_day
from voiceai.modules.campaigns.core.ingest import bad_compliance_value, normalize_phone, parse_chunk
from voiceai.modules.campaigns.core.outcomes import (
    OutcomeProcessor,
    as_utc,
    classify,
    match_signature,
    outcome_detail,
    parse_outcome_secrets,
)
from voiceai.modules.campaigns.core.report import build_report
from voiceai.modules.campaigns.core.scheduler import estimate_eta
from voiceai.modules.campaigns.errors import (
    CampaignConflictError,
    CampaignInvalidError,
    CampaignNotFoundError,
    CampaignSignatureError,
    CampaignUnavailableError,
)
from voiceai.modules.campaigns.exceptions import ensure_campaign_found
from voiceai.modules.campaigns.helpers import wire_attempt, wire_campaign, wire_recipient
from voiceai.modules.campaigns.models import Campaign
from voiceai.modules.campaigns.ports import Clock, IdGenerator, PartnerResolver, UploadSession
from voiceai.modules.campaigns.repository import CampaignsRepository
from voiceai.modules.campaigns.schemas import (
    CampaignCreate,
    ChunkResult,
    LeadListImport,
    LeadListImportResult,
    UploadComplete,
    UploadView,
)
from voiceai.modules.campaigns.static_methods import action_target, split_complete_utf8, tenant_allowed
from voiceai.modules.campaigns.utils import new_campaign, new_recipient

__all__ = ["CampaignsService"]

logger: logging.Logger = get_logger(C.MODULE_NAME)
AVG_ATTEMPT_SECONDS = 40.0


class CampaignsService:
    """Business rules for campaigns. The flag gate fails closed with the same 404 as an unknown id."""

    def __init__(
        self,
        repo: CampaignsRepository,
        clock: Clock,
        ids: IdGenerator,
        enabled_tenants: str,
        partners: PartnerResolver,
        outcomes: OutcomeProcessor | None = None,
        outcome_secrets: tuple[str, ...] = (),
    ) -> None:
        self._repo, self._clock, self._ids, self._enabled = repo, clock, ids, enabled_tenants
        self._partners, self._outcomes, self._secrets = partners, outcomes, parse_outcome_secrets(outcome_secrets)

    def _gate(self, tenant_id: str) -> None:
        if not tenant_allowed(self._enabled, tenant_id):
            raise CampaignNotFoundError(C.DISABLED_MESSAGE)

    async def _own(self, campaign_id: str, tenant_id: str) -> Campaign:
        self._gate(tenant_id)
        return ensure_campaign_found(await self._repo.campaigns.get(campaign_id), campaign_id, tenant_id)

    async def _view(self, campaign: Campaign) -> dict[str, Any]:  # why: wire payloads are JSON-shaped
        counts = {k.value: v for k, v in (await self._repo.recipients.count_by_status(campaign.campaign_id)).items()}
        pending = counts.get(C.RecipientStatus.PENDING.value, 0) + counts.get(C.RecipientStatus.LEASED.value, 0)
        eta = estimate_eta(pending, campaign.max_concurrency, AVG_ATTEMPT_SECONDS) if pending else None
        today = await self._daily_used(campaign)
        return wire_campaign(campaign, counts, eta, today)

    async def _daily_used(self, campaign: Campaign) -> int | None:
        """Calls counted today for a campaign with a daily limit; None when it has none."""
        if campaign.daily_call_cap is None or self._repo.daily is None:
            return None
        day = local_day(self._clock.now(), cap_zone(campaign.cap_timezone))
        return await self._repo.daily.used(campaign.campaign_id, day)

    async def create(self, body: CampaignCreate, tenant_id: str, user_id: str | None) -> dict[str, Any]:
        """Create a draft campaign."""
        self._gate(tenant_id)
        partner_id = await self._partners.partner_for_tenant(tenant_id)
        if not partner_id:
            raise CampaignInvalidError(C.NO_PARTNER_MESSAGE)
        campaign = new_campaign(body, tenant_id, user_id, self._ids, partner_id)
        await self._repo.campaigns.insert(campaign)
        logger.info("campaign created", extra={"campaign_id": campaign.campaign_id})
        return await self._view(campaign)

    async def get(self, campaign_id: str, tenant_id: str) -> dict[str, Any]:
        """Read one campaign with live counters and ETA."""
        return await self._view(await self._own(campaign_id, tenant_id))

    async def list_campaigns(self, tenant_id: str) -> list[dict[str, Any]]:
        """List this tenant's campaigns."""
        self._gate(tenant_id)
        return [await self._view(c) for c in await self._repo.campaigns.list_for_tenant(tenant_id)]

    async def act(self, campaign_id: str, action: str, tenant_id: str, user_id: str | None) -> dict[str, Any]:
        """start|pause|resume|stop as one compare-and-set; anything illegal is a 409."""
        if action not in C.ACTIONS:
            raise CampaignInvalidError("Unknown action", details={"action": action})
        campaign = await self._own(campaign_id, tenant_id)
        sources, target = action_target(action)
        if campaign.status not in sources:
            raise CampaignConflictError(
                "Illegal transition", details={"from": campaign.status.value, "to": target.value}
            )
        if action in ("start", "schedule") and not any(await self._repo.recipients.count_by_status(campaign_id)):
            raise CampaignInvalidError("Campaign has no recipients")
        if action == "schedule":
            when = campaign.scheduled_at
            if when is None:
                raise CampaignInvalidError("Set a start time before scheduling")
            if as_utc(when) <= self._clock.now():
                raise CampaignInvalidError("The start time is in the past", details={"scheduled_at": when.isoformat()})
        if not await self._repo.campaigns.cas_status(campaign_id, campaign.status, target):
            raise CampaignConflictError("Campaign changed concurrently; retry")
        await self._repo.campaigns.add_event(campaign_id, user_id, campaign.status.value, target.value)
        return await self.get(campaign_id, tenant_id)

    async def set_archived(
        self, campaign_id: str, archived: bool, tenant_id: str, user_id: str | None
    ) -> dict[str, Any]:
        """Archive or restore a draft, completed or stopped campaign (spec 0094); a live one is a 409."""
        campaign = await self._own(campaign_id, tenant_id)
        if campaign.status.value not in C.DELETABLE_STATUSES:
            raise CampaignConflictError(
                "Stop the campaign before archiving it", details={"status": campaign.status.value}
            )
        if campaign.archived != archived:
            if not await self._repo.campaigns.set_archived(campaign_id, C.DELETABLE_STATUSES, archived):
                raise CampaignConflictError("Campaign changed concurrently; retry")
            await self._repo.campaigns.add_event(
                campaign_id, user_id, campaign.status.value, "archived" if archived else "restored"
            )
        return await self.get(campaign_id, tenant_id)

    async def delete(self, campaign_id: str, tenant_id: str, user_id: str | None) -> dict[str, Any]:
        """Soft delete a draft, completed or stopped campaign; a live one is a 409 (spec 0093)."""
        campaign = await self._own(campaign_id, tenant_id)
        if campaign.status.value not in C.DELETABLE_STATUSES:
            raise CampaignConflictError(
                "Stop the campaign before deleting it", details={"status": campaign.status.value}
            )
        if not await self._repo.campaigns.soft_delete(campaign_id, C.DELETABLE_STATUSES):
            raise CampaignConflictError("Campaign changed concurrently; retry")
        await self._repo.campaigns.add_event(campaign_id, user_id, campaign.status.value, "deleted")
        return {"campaign_id": campaign_id, "deleted": True}

    async def retry_failed(self, campaign_id: str, tenant_id: str, user_id: str | None) -> dict[str, Any]:
        """Copy the failed and exhausted recipients into a NEW draft campaign (spec 0093); the source is untouched."""
        source = await self._own(campaign_id, tenant_id)
        if source.status.value not in C.RETRYABLE_STATUSES:
            raise CampaignConflictError(
                "Only a completed or stopped campaign can be retried", details={"status": source.status.value}
            )
        rows = []
        for status in (C.RecipientStatus.FAILED, C.RecipientStatus.EXHAUSTED):
            after: str | None = None
            while True:
                page = await self._repo.recipients.list_page(campaign_id, status, after, C.RETRY_PAGE_SIZE)
                rows.extend(page)
                if len(page) < C.RETRY_PAGE_SIZE:
                    break
                after = page[-1].recipient_id
        if not rows:
            raise CampaignInvalidError("No failed recipients to retry")
        body = CampaignCreate(
            name=(source.name[: C.MAX_NAME_LENGTH - len(C.RETRY_NAME_SUFFIX)] + C.RETRY_NAME_SUFFIX),
            agent_id=source.agent_id,
            from_numbers=source.from_numbers,
            max_concurrency=source.max_concurrency,
            shards=source.shards,
            max_attempts=source.max_attempts,
            retry_delay_seconds=source.retry_delay_seconds,
            retry_max_delay_seconds=source.retry_max_delay_seconds,
            pacing_ratio=source.pacing_ratio,
            max_call_seconds=source.max_call_seconds,
            daily_call_cap=source.daily_call_cap,
            cap_timezone=source.cap_timezone,
            purpose=source.purpose,  # type: ignore[arg-type]  # why: stored value came from the same Literal
            window_start=source.window_start,
            window_end=source.window_end,
        )
        fresh = new_campaign(body, tenant_id, user_id, self._ids, source.partner_id)
        await self._repo.campaigns.insert(fresh)
        now = self._clock.now()
        for row in rows:
            meta: dict[str, str] = {}
            if row.consent_source:
                meta["consent_source"] = row.consent_source
            if row.consent_at:
                meta["consent_at"] = row.consent_at.isoformat()
            if row.timezone and row.timezone_source == "csv":
                meta["timezone"] = row.timezone
            await self._repo.recipients.add(
                new_recipient(fresh, row.phone_e164, dict(row.variables), self._ids, meta), now
            )
        logger.info("campaign retry created", extra={"campaign_id": fresh.campaign_id, "source": campaign_id})
        return await self._view(fresh)

    async def start_upload(self, campaign_id: str, tenant_id: str) -> UploadView:
        """Open a resumable upload session."""
        await self._own(campaign_id, tenant_id)
        session = UploadSession(upload_id=self._ids.new_id(), campaign_id=campaign_id, errors=[])
        await self._repo.uploads.create(session)
        return UploadView(upload_id=session.upload_id)

    async def _session(self, campaign_id: str, upload_id: str, tenant_id: str) -> tuple[Campaign, UploadSession]:
        campaign = await self._own(campaign_id, tenant_id)
        session = await self._repo.uploads.get(upload_id)
        if session is None or session.campaign_id != campaign_id:
            raise CampaignNotFoundError(C.NOT_FOUND_MESSAGE)
        return campaign, session

    @staticmethod
    def _result(s: UploadSession) -> ChunkResult:
        return ChunkResult(
            upload_id=s.upload_id, offset=s.offset, accepted=s.accepted, duplicates=s.duplicates, invalid=s.invalid
        )

    async def append_chunk(
        self, campaign_id: str, upload_id: str, offset: int, data: bytes, tenant_id: str
    ) -> ChunkResult:
        """Append bytes at `offset`. Replaying an applied offset is a no-op; a gap is a 409."""
        campaign, s = await self._session(campaign_id, upload_id, tenant_id)
        if s.done:
            raise CampaignConflictError("Upload already completed")
        if len(data) > C.MAX_CHUNK_BYTES:
            raise CampaignInvalidError("Chunk too large")
        if offset < s.offset:
            return self._result(s)
        if offset > s.offset:
            raise CampaignConflictError("Chunk offset gap", details={"expected_offset": s.offset})
        await self._ingest(campaign, s, data, final=False)
        s.offset += len(data)
        await self._repo.uploads.save(s)
        return self._result(s)

    async def complete_upload(self, campaign_id: str, upload_id: str, tenant_id: str) -> UploadComplete:
        """Flush the unfinished last line and close the session (idempotent)."""
        campaign, s = await self._session(campaign_id, upload_id, tenant_id)
        if not s.done:
            await self._ingest(campaign, s, b"", final=True)
            s.done = True
            await self._repo.uploads.save(s)
        return UploadComplete(**self._result(s).model_dump(), errors=list(s.errors or []))

    async def _ingest(self, campaign: Campaign, s: UploadSession, data: bytes, *, final: bool) -> None:
        text, s.tail = split_complete_utf8(s.tail + data)
        if final and s.tail:
            raise CampaignInvalidError("Upload ends inside a UTF-8 character")
        parsed = parse_chunk(s.carry + text, s.header, s.line, final=final)
        s.carry, s.header, s.line = parsed.carry, parsed.header, parsed.next_line
        s.invalid += len(parsed.errors)
        s.errors = ((s.errors or []) + parsed.errors)[: C.MAX_ERROR_ROWS]
        total = sum((await self._repo.recipients.count_by_status(campaign.campaign_id)).values())
        for phone, variables, meta in parsed.rows:
            if total >= C.MAX_RECIPIENTS_PER_CAMPAIGN:
                raise CampaignInvalidError("Campaign recipient limit reached")
            if await self._repo.recipients.add(
                new_recipient(campaign, phone, variables, self._ids, meta), self._clock.now()
            ):
                s.accepted, total = s.accepted + 1, total + 1
            else:
                s.duplicates += 1

    async def import_leads(
        self, campaign_id: str, entries: list[dict[str, Any]], body: LeadListImport, tenant_id: str
    ) -> LeadListImportResult:
        """Copy saved leads into the campaign with the same per-row rules as a CSV upload (spec 0091).

        `entries` are the lead_lists module's dial entries (`to_number` + `variables`); the caller already
        scoped them to the request tenant. Compliance columns inside a lead's variables win over the request pair.
        """
        campaign = await self._own(campaign_id, tenant_id)
        out = LeadListImportResult(accepted=0, duplicates=0, invalid=0, errors=[])
        total = sum((await self._repo.recipients.count_by_status(campaign.campaign_id)).values())
        for row_number, entry in enumerate(entries, start=1):
            variables = {str(k): "" if v is None else str(v) for k, v in dict(entry.get("variables") or {}).items()}
            meta = {k: variables.pop(k).strip() for k in C.COMPLIANCE_COLUMNS if variables.get(k, "").strip()}
            for key in C.COMPLIANCE_COLUMNS:
                variables.pop(key, None)
            if body.consent_source is not None and body.consent_at is not None:
                meta.setdefault("consent_source", body.consent_source)
                meta.setdefault("consent_at", body.consent_at.isoformat())
            phone = normalize_phone(str(entry.get("to_number") or ""))
            problem = "invalid phone" if phone is None else bad_compliance_value(meta)
            if phone is None or problem is not None:
                out.invalid += 1
                if len(out.errors) < C.MAX_ERROR_ROWS:
                    out.errors.append((row_number, problem or "invalid phone"))
                continue
            if total >= C.MAX_RECIPIENTS_PER_CAMPAIGN:
                raise CampaignInvalidError("Campaign recipient limit reached")
            if await self._repo.recipients.add(
                new_recipient(campaign, phone, variables, self._ids, meta), self._clock.now()
            ):
                out.accepted, total = out.accepted + 1, total + 1
            else:
                out.duplicates += 1
        return out

    async def list_recipients(
        self, campaign_id: str, tenant_id: str, status: str | None, after: str | None, limit: int
    ) -> list[dict[str, Any]]:  # why: wire payloads are JSON-shaped
        """Cursor page of recipients, optionally filtered by status."""
        await self._own(campaign_id, tenant_id)
        try:
            wanted = C.RecipientStatus(status) if status else None
        except ValueError as exc:
            raise CampaignInvalidError("Unknown status filter") from exc
        rows = await self._repo.recipients.list_page(campaign_id, wanted, after, min(max(limit, 1), 500))
        return [wire_recipient(r) for r in rows]

    async def receive_outcome(self, body: bytes, signature: str, event_id: str | None) -> dict[str, str]:
        """Authenticate a Talko `call.completed` delivery and apply it. Unknown refs answer 200 `ignored`."""
        signer = (
            None
            if self._outcomes is None or not self._secrets or len(body) > C.OUTCOME_BODY_MAX_BYTES
            else match_signature(self._secrets, signature, body, self._clock.now())
        )
        if signer is None:
            raise CampaignSignatureError(C.SIGNATURE_MESSAGE)
        try:
            payload = json.loads(body)
            ref = payload.get("external_ref")
            report = classify(payload.get("call_status"), payload.get("talk_time"), outcome_detail(payload))
        except (ValueError, AttributeError) as exc:
            raise CampaignInvalidError(C.BAD_OUTCOME_MESSAGE) from exc
        if not isinstance(ref, str) or not ref:
            return {"result": "ignored"}
        result = await self._outcomes.apply(ref, report, event_id, signer.partner_id)
        if result == "deferred":
            raise CampaignUnavailableError(C.DEFERRED_MESSAGE)
        return {"result": result}

    async def dnc_add(self, tenant_id: str, user_id: str | None, phones: list[str]) -> dict[str, int]:
        """Add numbers to the tenant's do-not-call list; takes effect on the very next dial decision."""
        self._gate(tenant_id)
        valid = sorted({p for raw in phones if (p := normalize_phone(raw))})
        if len(phones) > C.MAX_DNC_BATCH:
            raise CampaignInvalidError(f"At most {C.MAX_DNC_BATCH} numbers per request")
        added = await self._repo.dnc.add(tenant_id, valid, "manual", user_id)
        return {"added": added, "already_listed": len(valid) - added, "invalid": len(phones) - len(valid)}

    async def dnc_remove(self, tenant_id: str, phones: list[str]) -> dict[str, int]:
        """Remove numbers from the tenant's list."""
        self._gate(tenant_id)
        valid = sorted({p for raw in phones if (p := normalize_phone(raw))})
        return {"removed": await self._repo.dnc.remove(tenant_id, valid)}

    async def dnc_list(self, tenant_id: str, after: str | None, limit: int) -> list[str]:
        """One page of the tenant's list."""
        self._gate(tenant_id)
        return await self._repo.dnc.list_page(tenant_id, after, min(max(limit, 1), 500))

    async def report(self, campaign_id: str, tenant_id: str) -> dict[str, Any]:  # why: wire payload is JSON-shaped
        """Honest report: every number is computed from stored rows, with its denominator and consistency checks."""
        campaign = await self._own(campaign_id, tenant_id)
        recipients = await self._repo.recipients.exact_counts(campaign.campaign_id)
        attempts = await self._repo.attempts.summary(campaign.campaign_id)
        return build_report(campaign.campaign_id, recipients, attempts, self._clock.now())

    async def timeline(self, campaign_id: str, recipient_id: str, tenant_id: str) -> dict[str, Any]:
        """One recipient's attempts in order, with outcome, billing and recording link."""
        await self._own(campaign_id, tenant_id)
        recipient = await self._repo.recipients.get(recipient_id)
        if recipient is None or recipient.campaign_id != campaign_id:
            raise CampaignNotFoundError(C.DISABLED_MESSAGE)
        rows = await self._repo.attempts.list_for_recipient(recipient_id)
        return {"recipient": wire_recipient(recipient), "attempts": [wire_attempt(a) for a in rows]}
