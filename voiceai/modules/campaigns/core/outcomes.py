"""Outcome ingestion: webhook signature, call classification, attempt/recipient resolution and charging.

Pure given the ports. Every write is a compare-and-set, so a webhook replay, a reconciler pass and a
crash at any point converge on one result and at most one charge.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from voiceai.common.logger import get_logger
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.disposition import disposition
from voiceai.modules.campaigns.core.retry import Unit, park_for_retry, unit_random
from voiceai.modules.campaigns.models import Attempt
from voiceai.modules.campaigns.ports import (
    AttemptStore,
    BillingPort,
    BillingRejected,
    CampaignStore,
    Clock,
    OutcomeReport,
    RecipientStore,
)

logger: logging.Logger = get_logger(C.MODULE_NAME)
RESOLVABLE = (C.AttemptState.ACCEPTED, C.AttemptState.UNKNOWN)


@dataclass(frozen=True)
class OutcomeSecret:
    """One signing secret; `partner_id` binds it to the partner it was issued for (None = any, the legacy form)."""

    value: str
    partner_id: str | None = None


def parse_outcome_secrets(entries: Sequence[str]) -> tuple[OutcomeSecret, ...]:
    """`secret` or `partner_id:secret` per entry. Secrets are url-safe, so the last `:` always splits them."""
    out: list[OutcomeSecret] = []
    for raw in entries:
        entry = raw.strip()
        if not entry:
            continue
        partner, sep, value = entry.rpartition(":")
        out.append(OutcomeSecret(value, partner or None) if sep and value else OutcomeSecret(entry))
    return tuple(out)


def match_signature(secrets: Sequence[OutcomeSecret], header: str, body: bytes, now: datetime) -> OutcomeSecret | None:
    """Check Talko's `t=<unix>,v1=<hex>` header: HMAC-SHA256 over `"<t>.<body>"`, constant time, bounded skew.

    Returns the secret that signed it (so the caller can hold the event to that secret's partner), else None.
    """
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    stamp, given = parts.get("t", ""), parts.get("v1", "")
    if not stamp.isdigit() or not given:
        return None
    if abs(now.timestamp() - int(stamp)) > C.OUTCOME_TOLERANCE_SECONDS:
        return None
    message = stamp.encode() + b"." + body
    matched: OutcomeSecret | None = None
    for secret in secrets:  # no early exit: timing must not reveal which secret matched
        expected = hmac.new(secret.value.encode(), message, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, given) and matched is None:
            matched = secret
    return matched


def verify_signature(secrets: Sequence[str], header: str, body: bytes, now: datetime) -> bool:
    """True when any plain secret signed the header."""
    return match_signature([OutcomeSecret(s) for s in secrets], header, body, now) is not None


def classify(call_status: str | None, talk_time: object, detail: dict[str, str | int] | None = None) -> OutcomeReport:
    """Map Talko's call status to an attempt outcome; only answered calls with talk time are billable."""
    seconds = int(talk_time) if isinstance(talk_time, (int, float)) and talk_time > 0 else 0
    status = normalize_status(call_status)
    if status == "answered":
        return OutcomeReport(C.AttemptState.ANSWERED if seconds else C.AttemptState.MISSED, seconds, detail or {})
    if C.STATUS_OUTCOMES.get(status) == "missed":
        return OutcomeReport(C.AttemptState.MISSED, 0, detail or {})
    return OutcomeReport(C.AttemptState.FAILED, 0, detail or {})


def as_utc(moment: datetime) -> datetime:
    """Mongo returns naive datetimes (UTC); treat them as UTC so they compare with aware clocks."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def normalize_status(call_status: str | None) -> str:
    """Lower case with spaces and hyphens as `_`, so `No Answer`, `no-answer` and `no_answer` are one key."""
    return (call_status or "").strip().lower().replace("-", "_").replace(" ", "_")


@dataclass
class OutcomeProcessor:
    """Applies outcomes and settles charges."""

    attempts: AttemptStore
    recipients: RecipientStore
    campaigns: CampaignStore
    billing: BillingPort
    clock: Clock
    unit: Unit = unit_random

    async def apply(
        self, attempt_id: str, report: OutcomeReport, event_id: str | None = None, partner_id: str | None = None
    ) -> str:
        """Returns `ignored` (unknown ref or another partner's), `deferred` (dial in flight), `duplicate` or `applied`.

        `partner_id` is the partner whose secret signed the event; a call that belongs to a different partner is
        ignored, so one partner's secret can never settle another partner's attempt.
        """
        attempt = await self.attempts.get(attempt_id)
        if attempt is None:
            return "ignored"
        if partner_id is not None and attempt.partner_id != partner_id:
            logger.warning("outcome for another partner's attempt ignored (attempt %s)", attempt_id)
            return "ignored"
        if attempt.state == C.AttemptState.RESERVED:
            return "deferred"
        won = False
        detail = dict(report.detail)
        if attempt.call_id:
            detail.pop("call_id", None)  # never replace the id Talko gave at dial time
        for expected in RESOLVABLE:
            won = await self.attempts.cas_state(
                attempt_id,
                expected=expected,
                new=report.state,
                talk_seconds=report.talk_seconds,
                outcome_at=self.clock.now(),
                outcome_event_id=event_id,
                disposition=disposition(
                    report.state,
                    report.talk_seconds,
                    str(report.detail.get("raw_status", "")),
                    str(report.detail.get("hangup_cause", "")),
                ),
                disposition_version=C.DISPOSITION_VERSION,
                **detail,
                billing_state=(
                    C.BillingState.PENDING if report.state == C.AttemptState.ANSWERED else C.BillingState.NOT_APPLICABLE
                ),
            )
            if won:
                break
        if not won:
            return "duplicate"
        await self._advance_recipient(attempt, report)
        if report.state == C.AttemptState.ANSWERED:
            await self.settle(await self.attempts.get(attempt_id) or attempt)
        return "applied"

    async def _advance_recipient(self, attempt: Attempt, report: OutcomeReport) -> None:
        """Answered/failed finish the recipient; a missed call is retried per the campaign policy (never an answer)."""
        for expected in (C.RecipientStatus.AWAITING_OUTCOME, C.RecipientStatus.DIALING, C.RecipientStatus.FAILED):
            if report.state == C.AttemptState.MISSED:
                campaign = await self.campaigns.get(attempt.campaign_id)
                recipient = await self.recipients.get(attempt.recipient_id)
                if campaign is not None and recipient is not None:
                    if await park_for_retry(
                        self.recipients,
                        attempt.recipient_id,
                        expected=expected,
                        token=None,
                        campaign=campaign,
                        attempts_used=recipient.attempt_count,
                        now=self.clock.now(),
                        unit=self.unit(),
                    ):
                        return
                    continue
            target = C.RecipientStatus.ANSWERED if report.state == C.AttemptState.ANSWERED else C.RecipientStatus.FAILED
            if expected == C.RecipientStatus.FAILED and target == expected:
                return  # already failed (a late failure changes nothing)
            if await self.recipients.cas(
                attempt.recipient_id, expected=expected, token=None, new=target, lease_until=None, skip_reason=None
            ):
                return

    async def settle(self, attempt: Attempt) -> None:
        """Charge a pending attempt once; transient errors leave it pending for the reconciler."""
        if attempt.billing_state != C.BillingState.PENDING:
            return
        try:
            result = await self.billing.charge_call(
                partner_id=attempt.partner_id, charge_ref=attempt.attempt_id, talk_seconds=attempt.talk_seconds
            )
        except BillingRejected:
            await self.attempts.cas_billing(
                attempt.attempt_id, expected=C.BillingState.PENDING, new=C.BillingState.FAILED
            )
            logger.warning("campaign charge refused", extra={"attempt_id": attempt.attempt_id})
            return
        except Exception:  # why: wallet/transport trouble is retryable; the charge is idempotent per attempt
            logger.warning("campaign charge failed, will retry", extra={"attempt_id": attempt.attempt_id})
            return
        await self.attempts.cas_billing(
            attempt.attempt_id,
            expected=C.BillingState.PENDING,
            new=C.BillingState.CHARGED if result.charged else C.BillingState.NOT_APPLICABLE,
            charge_txn_id=result.transaction_id,
        )

    async def reconcile(self, source: object | None, batch: int = 200) -> int:
        """Resolve stale `accepted` attempts, give up as `unknown`, and retry pending charges."""
        now = self.clock.now()
        touched = 0
        ask_after = now - timedelta(minutes=C.RECONCILE_AFTER_MINUTES)
        give_up = now - timedelta(minutes=C.GIVE_UP_AFTER_MINUTES)
        work = (
            *(await self.attempts.stale(C.AttemptState.ACCEPTED, ask_after, batch)),
            # A dial that timed out is `unknown` from the start; ask about it too, but only until the deadline.
            *(await self.attempts.stale(C.AttemptState.UNKNOWN, ask_after, batch, after=give_up)),
        )
        for attempt in work:
            report = await source.fetch(attempt) if source is not None else None  # type: ignore[attr-defined]
            if report is not None:
                touched += await self.apply(attempt.attempt_id, report) == "applied"
            elif (
                attempt.state == C.AttemptState.ACCEPTED and attempt.started_at and as_utc(attempt.started_at) < give_up
            ):
                touched += await self.attempts.cas_state(
                    attempt.attempt_id, expected=C.AttemptState.ACCEPTED, new=C.AttemptState.UNKNOWN
                )
        for attempt in await self.attempts.billing_due(now - timedelta(seconds=C.CHARGE_RETRY_SECONDS), batch):
            await self.settle(attempt)
            touched += 1
        return touched


def outcome_detail(payload: dict[str, object]) -> dict[str, str | int]:
    """Raw carrier fields worth keeping on the attempt (bounded; recording links must be https)."""
    out: dict[str, str | int] = {}
    for src, dst in (("call_status", "raw_status"), ("hangup_cause", "hangup_cause"), ("hangup_by", "hangup_by")):
        value = payload.get(src)
        if isinstance(value, str) and value:
            out[dst] = value[: C.MAX_RAW_FIELD]
    total = payload.get("total_call_duration")
    if isinstance(total, (int, float)) and total > 0:
        out["total_seconds"] = int(total)
    call_id = payload.get("call_id")
    if isinstance(call_id, str) and 0 < len(call_id) <= C.EXTERNAL_REF_MAX * 2:
        out["call_id"] = call_id
    url = payload.get("call_recording")
    if isinstance(url, str) and url.startswith("https://") and len(url) <= 1024:
        out["recording_url"] = url
    return out
