"""Persisted lead-list rows: one list header plus its leads (Feature 1, M-lead-lists).

Mongo-native by design (no Postgres anywhere in this codebase): dedup across a
CSV upload is enforced by the service at write time per `duplicate_option`,
not by a driver-level unique index — v1 writes one list at a time under a
single caller, so the check-then-act window the service reads with is not a
concurrent-write race in practice. `LeadList.lead_count` is denormalized so
list screens never page every lead just to show a count.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from voiceai.database.base import BaseFields
from voiceai.modules.lead_lists.constants import DuplicateOption, SourceType, SyncMode

__all__ = ["CampaignLead", "LeadList"]


class LeadList(BaseFields):
    """One uploaded audience: CSV-sourced, snapshot-synced (v1 scope).

    Attributes:
        list_id: Natural key, also pinned as `id` by the repository.
        name: Caller-chosen label.
        source_type: Always `"csv_upload"` in v1 — no CRM-sync source exists yet.
        field_mapping: CSV column name -> target (`"phone"`, `"name"`, or any
            other key, which lands in `CampaignLead.custom_fields`).
        duplicate_option: How a phone already in this list is handled on
            upload (`skip` keeps the stored row, `overwrite` replaces it,
            `clone` keeps both as distinct rows).
        lead_count: Denormalized row count, updated on every write.
        sync_mode: Always `"snapshot"` in v1 — `live_sync` is deferred (no
            CRM source to sync from).
        last_synced_at: ISO timestamp of the upload that populated this list.
    """

    list_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    source_type: SourceType = "csv_upload"
    field_mapping: dict[str, str] = Field(default_factory=dict)
    duplicate_option: DuplicateOption = "skip"
    lead_count: int = 0
    sync_mode: SyncMode = "snapshot"
    last_synced_at: str | None = None


class CampaignLead(BaseFields):
    """One lead row belonging to a `LeadList`.

    Attributes:
        lead_id: Natural key, also pinned as `id` by the repository.
        lead_list_id: The owning list (repository filter; a delete of the
            list cascades here at the application level — no ORM/FK cascade
            exists anywhere in this codebase).
        phone: Dial target, mapped from the CSV via `field_mapping["phone"]`.
        name: Display name, when the CSV mapped a column to `"name"`.
        custom_fields: Every other mapped column, verbatim — these ride into
            `BatchEntry.variables` at materialization time.
    """

    lead_id: str = Field(..., min_length=1)
    lead_list_id: str = Field(..., min_length=1)
    phone: str = Field(..., min_length=1)
    name: str | None = None
    custom_fields: dict[str, Any] = Field(default_factory=dict)  # why: CSV columns are free-form
