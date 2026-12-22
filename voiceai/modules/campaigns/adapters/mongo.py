"""Mongo stores: every mutation is one atomic `find_one_and_update` / `update_many` (no read-modify-write)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from voiceai.database.constants import Collections
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.models import Attempt, Campaign, Recipient
from voiceai.modules.campaigns.ports import AttemptSummary, UploadSession

ID = "_id"
_ENSURED: set[int] = set()  # why: services are per-request; indexes are per database handle
MAX_LIST = 1000


class MongoIndexes:
    """Creates the module's indexes once per process, before the first operation (never assumed present)."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self._done = False

    async def ensure(self) -> None:
        """Idempotently create every index."""
        if self._done or id(self._db) in _ENSURED:
            return
        recipients = self._db[Collections.CAMPAIGN_RECIPIENTS.value]
        await recipients.create_index([("campaign_id", ASCENDING), ("phone_e164", ASCENDING)], unique=True)
        await recipients.create_index(
            [("campaign_id", ASCENDING), ("shard", ASCENDING), ("queue_at", ASCENDING)],
            partialFilterExpression={"status": C.RecipientStatus.PENDING.value},
        )
        await recipients.create_index([("campaign_id", ASCENDING), ("status", ASCENDING)])
        await recipients.create_index(
            [("status", ASCENDING), ("lease_until", ASCENDING)],
            partialFilterExpression={
                "status": {"$in": [C.RecipientStatus.LEASED.value, C.RecipientStatus.DIALING.value]}
            },
        )
        attempts = self._db[Collections.CAMPAIGN_ATTEMPTS.value]
        await attempts.create_index([("attempt_id", ASCENDING)], unique=True)
        await attempts.create_index([("recipient_id", ASCENDING), ("started_at", ASCENDING)])
        await attempts.create_index([("state", ASCENDING), ("started_at", ASCENDING)])
        await attempts.create_index([("campaign_id", ASCENDING), ("state", ASCENDING), ("disposition", ASCENDING)])
        for key in ("campaign_id", "partner_id", "from_did"):
            await attempts.create_index([(key, ASCENDING), ("state", ASCENDING)])
        await attempts.create_index(
            [("billing_state", ASCENDING), ("outcome_at", ASCENDING)],
            partialFilterExpression={"billing_state": C.BillingState.PENDING.value},
        )
        await self._db[Collections.CAMPAIGN_COUNTERS.value].create_index([("campaign_id", ASCENDING)])
        await self._db[Collections.CAMPAIGN_DAILY_COUNTS.value].create_index(
            [("campaign_id", ASCENDING), ("day", ASCENDING)], unique=True
        )
        await self._db[Collections.DNC_ENTRIES.value].create_index(
            [("tenant_id", ASCENDING), ("phone_e164", ASCENDING)], unique=True
        )
        await self._db[Collections.CAMPAIGNS.value].create_index([("tenant_id", ASCENDING), ("status", ASCENDING)])
        _ENSURED.add(id(self._db))
        self._done = True


def _doc(model: Any, item_id: str) -> dict[str, Any]:
    document: dict[str, Any] = model.model_dump(exclude={"id"})
    document[ID] = item_id
    return document


def _model(model_type: Any, document: dict[str, Any]) -> Any:
    payload = dict(document)
    payload["id"] = payload.pop(ID)
    return model_type.model_validate(payload)


class MongoCampaignStore:
    """Campaigns collection."""

    def __init__(self, db: Any, indexes: MongoIndexes) -> None:
        self._c = db[Collections.CAMPAIGNS.value]
        self._events = db[Collections.CAMPAIGN_EVENTS.value]
        self._ix = indexes

    async def get(self, campaign_id: str) -> Campaign | None:
        """Active campaign by id."""
        await self._ix.ensure()
        doc = await self._c.find_one({ID: campaign_id, "is_active": True})
        return _model(Campaign, doc) if doc else None

    async def cas_status(self, campaign_id: str, expected: C.CampaignStatus, new: C.CampaignStatus) -> bool:
        """Move status only if it is still `expected`."""
        await self._ix.ensure()
        updated = await self._c.find_one_and_update(
            {ID: campaign_id, "status": expected.value}, {"$set": {"status": new.value}, "$inc": {"version": 1}}
        )
        return updated is not None

    async def list_running(self) -> list[Campaign]:
        """All running campaigns."""
        await self._ix.ensure()
        cursor = self._c.find({"status": C.CampaignStatus.RUNNING.value, "is_active": True}).limit(MAX_LIST)
        return [_model(Campaign, d) async for d in cursor]

    async def list_due_scheduled(self, now: datetime) -> list[Campaign]:
        """Scheduled campaigns whose start time has come."""
        await self._ix.ensure()
        cursor = self._c.find(
            {"status": C.CampaignStatus.SCHEDULED.value, "is_active": True, "scheduled_at": {"$lte": now}}
        ).limit(MAX_LIST)
        return [_model(Campaign, d) async for d in cursor]

    async def insert(self, campaign: Campaign) -> None:
        """Store a campaign."""
        await self._ix.ensure()
        await self._c.replace_one({ID: campaign.campaign_id}, _doc(campaign, campaign.campaign_id), upsert=True)

    async def list_for_tenant(self, tenant_id: str) -> list[Campaign]:
        """A tenant's campaigns, oldest first."""
        await self._ix.ensure()
        cursor = self._c.find({"tenant_id": tenant_id, "is_active": True}).sort("created_at", ASCENDING).limit(MAX_LIST)
        return [_model(Campaign, d) async for d in cursor]

    async def set_archived(self, campaign_id: str, allowed: frozenset[str], archived: bool) -> bool:
        """Set the archive flag only while the status is in `allowed` and the flag differs."""
        await self._ix.ensure()
        updated = await self._c.find_one_and_update(
            {ID: campaign_id, "is_active": True, "status": {"$in": sorted(allowed)}, "archived": {"$ne": archived}},
            {"$set": {"archived": archived}, "$inc": {"version": 1}},
        )
        return updated is not None

    async def soft_delete(self, campaign_id: str, allowed: frozenset[str]) -> bool:
        """Hide a campaign (rows, attempts and billing are kept) only while its status is in `allowed`."""
        await self._ix.ensure()
        updated = await self._c.find_one_and_update(
            {ID: campaign_id, "is_active": True, "status": {"$in": sorted(allowed)}},
            {"$set": {"is_active": False}, "$inc": {"version": 1}},
        )
        return updated is not None

    async def add_event(self, campaign_id: str, actor: str | None, old: str, new: str) -> None:
        """Append one audit row."""
        await self._events.insert_one(
            {"campaign_id": campaign_id, "actor": actor, "from": old, "to": new, "at": datetime.utcnow()}  # noqa: DTZ003
        )


class MongoRecipientStore:
    """Recipients collection."""

    def __init__(self, db: Any, indexes: MongoIndexes) -> None:
        self._c = db[Collections.CAMPAIGN_RECIPIENTS.value]
        self._counters = db[Collections.CAMPAIGN_COUNTERS.value]
        self._ix = indexes

    async def _bump(self, campaign_id: str, shard: int, deltas: dict[str, int]) -> None:
        """`$inc` one (campaign, shard) counter doc: many small docs, never one hot document."""
        inc = {f"counts.{status}": n for status, n in deltas.items() if n}
        if inc:
            await self._counters.update_one(
                {ID: f"{campaign_id}:{shard}"},
                {"$inc": inc, "$setOnInsert": {"campaign_id": campaign_id, "shard": shard}},
                upsert=True,
            )

    async def add(self, recipient: Recipient, now: datetime) -> bool:
        """Insert unless (campaign, phone) exists; the unique index decides, so uploads cannot double-insert."""
        await self._ix.ensure()
        recipient.queue_at = now
        try:
            await self._c.insert_one(_doc(recipient, recipient.recipient_id))
        except DuplicateKeyError:
            return False
        await self._bump(recipient.campaign_id, recipient.shard, {recipient.status.value: 1})
        return True

    async def claim_batch(
        self, campaign_id: str, shards: frozenset[int], limit: int, now: datetime, token: str, lease_until: datetime
    ) -> list[Recipient]:
        """Batched CAS: pick due ids, flip `pending -> leased` only where still pending, read back only my token."""
        await self._ix.ensure()
        if not shards:
            return []
        due = (
            self._c.find(
                {
                    "campaign_id": campaign_id,
                    "status": "pending",
                    "shard": {"$in": sorted(shards)},
                    "queue_at": {"$lte": now},
                },
                {ID: 1},
            )
            .sort("queue_at", ASCENDING)
            .limit(limit)
        )
        ids = [d[ID] async for d in due]
        if not ids:
            return []
        await self._c.update_many(
            {ID: {"$in": ids}, "status": "pending"},
            {
                "$set": {"status": "leased", "lease_token": token, "lease_until": lease_until, "queue_at": None},
                "$inc": {"version": 1},
            },
        )
        mine = self._c.find({"campaign_id": campaign_id, "status": "leased", "lease_token": token})
        rows = [_model(Recipient, d) async for d in mine]
        per_shard: dict[int, int] = {}
        for r in rows:
            per_shard[r.shard] = per_shard.get(r.shard, 0) + 1
        for shard, n in per_shard.items():
            await self._bump(campaign_id, shard, {"pending": -n, "leased": n})
        return rows

    async def get(self, recipient_id: str) -> Recipient | None:
        """One recipient."""
        await self._ix.ensure()
        doc = await self._c.find_one({ID: recipient_id})
        return _model(Recipient, doc) if doc else None

    async def cas(
        self,
        recipient_id: str,
        *,
        expected: C.RecipientStatus,
        token: str | None,
        new: C.RecipientStatus,
        **fields: Any,
    ) -> bool:
        """Atomic transition guarded by expected status and (optionally) lease token."""
        await self._ix.ensure()
        selector: dict[str, Any] = {ID: recipient_id, "status": expected.value}
        if token is not None:
            selector["lease_token"] = token
        update = {"$set": {"status": new.value, **fields}, "$inc": {"version": 1}}
        before = await self._c.find_one_and_update(selector, update)
        if before is None:
            return False
        await self._bump(before["campaign_id"], before["shard"], {expected.value: -1, new.value: 1})
        return True

    async def expired(self, status: C.RecipientStatus, now: datetime, limit: int) -> list[Recipient]:
        """Rows in `status` whose lease ran out."""
        await self._ix.ensure()
        cursor = self._c.find({"status": status.value, "lease_until": {"$lte": now}}).limit(limit)
        return [_model(Recipient, d) async for d in cursor]

    async def count_by_status(self, campaign_id: str) -> dict[C.RecipientStatus, int]:
        """Counts from the per-shard rollup counters (at most `shards` small documents)."""
        await self._ix.ensure()
        totals: dict[str, int] = {}
        async for doc in self._counters.find({"campaign_id": campaign_id}):
            for status, n in (doc.get("counts") or {}).items():
                totals[status] = totals.get(status, 0) + n
        return {C.RecipientStatus(k): v for k, v in totals.items() if v}

    async def exact_counts(self, campaign_id: str) -> dict[C.RecipientStatus, int]:
        """Ground truth: grouped scan of the recipient rows (slow; drift checks only)."""
        await self._ix.ensure()
        pipeline = [{"$match": {"campaign_id": campaign_id}}, {"$group": {ID: "$status", "n": {"$sum": 1}}}]
        return {C.RecipientStatus(d[ID]): d["n"] async for d in self._c.aggregate(pipeline)}

    async def recount(self, campaign_id: str) -> dict[C.RecipientStatus, int]:
        """Rewrite counters from ground truth; returns drift (counter minus truth).

        Best effort while transitions are in flight: a change landing between the scan and the rewrite is
        re-detected by the next pass, so it is safe to run repeatedly.
        """
        await self._ix.ensure()
        before = await self.count_by_status(campaign_id)
        pipeline = [
            {"$match": {"campaign_id": campaign_id}},
            {"$group": {ID: {"shard": "$shard", "status": "$status"}, "n": {"$sum": 1}}},
        ]
        fresh: dict[int, dict[str, int]] = {}
        truth: dict[C.RecipientStatus, int] = {}
        async for d in self._c.aggregate(pipeline):
            shard, status, n = d[ID]["shard"], d[ID]["status"], d["n"]
            fresh.setdefault(shard, {})[status] = n
            truth[C.RecipientStatus(status)] = truth.get(C.RecipientStatus(status), 0) + n
        await self._counters.delete_many({"campaign_id": campaign_id})
        for shard, counts in fresh.items():
            await self._counters.insert_one(
                {ID: f"{campaign_id}:{shard}", "campaign_id": campaign_id, "shard": shard, "counts": counts}
            )
        drift = {s: before.get(s, 0) - truth.get(s, 0) for s in set(before) | set(truth)}
        return {s: d for s, d in drift.items() if d}

    async def list_page(
        self, campaign_id: str, status: C.RecipientStatus | None, after: str | None, limit: int
    ) -> list[Recipient]:
        """Cursor page ordered by id."""
        await self._ix.ensure()
        selector: dict[str, Any] = {"campaign_id": campaign_id}
        if status is not None:
            selector["status"] = status.value
        if after is not None:
            selector[ID] = {"$gt": after}
        cursor = self._c.find(selector).sort(ID, ASCENDING).limit(limit)
        return [_model(Recipient, d) async for d in cursor]


class MongoAttemptStore:
    """Attempts collection."""

    def __init__(self, db: Any, indexes: MongoIndexes) -> None:
        self._c = db[Collections.CAMPAIGN_ATTEMPTS.value]
        self._ix = indexes

    async def insert(self, attempt: Attempt) -> None:
        """Write the attempt row (must precede the carrier call)."""
        await self._ix.ensure()
        try:
            await self._c.insert_one(_doc(attempt, attempt.attempt_id))
        except DuplicateKeyError as exc:
            raise ValueError("duplicate attempt_id") from exc

    async def cas_state(self, attempt_id: str, *, expected: C.AttemptState, new: C.AttemptState, **fields: Any) -> bool:
        """Atomic state change."""
        await self._ix.ensure()
        updated = await self._c.find_one_and_update(
            {ID: attempt_id, "state": expected.value}, {"$set": {"state": new.value, **fields}}
        )
        return updated is not None

    async def open_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Attempts still `reserved` for a recipient."""
        await self._ix.ensure()
        cursor = self._c.find({"recipient_id": recipient_id, "state": C.AttemptState.RESERVED.value})
        return [_model(Attempt, d) async for d in cursor]

    async def get(self, attempt_id: str) -> Attempt | None:
        """One attempt by id."""
        await self._ix.ensure()
        doc = await self._c.find_one({ID: attempt_id})
        return _model(Attempt, doc) if doc else None

    async def cas_billing(
        self, attempt_id: str, *, expected: C.BillingState, new: C.BillingState, **fields: Any
    ) -> bool:
        """Atomic billing-state change."""
        await self._ix.ensure()
        updated = await self._c.find_one_and_update(
            {ID: attempt_id, "billing_state": expected.value}, {"$set": {"billing_state": new.value, **fields}}
        )
        return updated is not None

    async def stale(
        self, state: C.AttemptState, before: datetime, limit: int, after: datetime | None = None
    ) -> list[Attempt]:
        """Attempts in `state` started before `before` (and after `after`, when given)."""
        await self._ix.ensure()
        window: dict[str, datetime] = {"$lt": before} if after is None else {"$lt": before, "$gt": after}
        cursor = self._c.find({"state": state.value, "started_at": window}).limit(limit)
        return [_model(Attempt, d) async for d in cursor]

    async def count_in_flight(
        self, *, campaign_id: str | None = None, partner_id: str | None = None, from_did: str | None = None
    ) -> int:
        """Attempts holding a call slot (`reserved`/`accepted`) for one key (indexed)."""
        await self._ix.ensure()
        key = (
            {"campaign_id": campaign_id}
            if campaign_id is not None
            else {"partner_id": partner_id}
            if partner_id is not None
            else {"from_did": from_did}
        )
        holding = [C.AttemptState.RESERVED.value, C.AttemptState.ACCEPTED.value]
        return int(await self._c.count_documents({**key, "state": {"$in": holding}}))

    async def summary(self, campaign_id: str) -> AttemptSummary:
        """One `$group` per facet over the campaign's attempts (indexed on campaign_id)."""
        await self._ix.ensure()
        out = AttemptSummary()
        pipeline = [
            {"$match": {"campaign_id": campaign_id}},
            {
                "$group": {
                    "_id": {"s": "$state", "d": {"$ifNull": ["$disposition", "in_flight"]}, "b": "$billing_state"},
                    "n": {"$sum": 1},
                    "talk": {"$sum": {"$ifNull": ["$talk_seconds", 0]}},
                }
            },
        ]
        async for g in self._c.aggregate(pipeline):
            key, n = g["_id"], int(g["n"])
            out.total += n
            out.talk_seconds += int(g["talk"])
            for bucket, k in ((out.by_state, key["s"]), (out.by_disposition, key["d"]), (out.by_billing, key["b"])):
                bucket[k] = bucket.get(k, 0) + n
        return out

    async def list_for_recipient(self, recipient_id: str) -> list[Attempt]:
        """Attempts of one recipient, oldest first."""
        await self._ix.ensure()
        cursor = self._c.find({"recipient_id": recipient_id}).sort("started_at", ASCENDING)
        return [_model(Attempt, d) async for d in cursor]

    async def billing_due(self, before: datetime, limit: int) -> list[Attempt]:
        """Answered attempts with an unfinished charge."""
        await self._ix.ensure()
        cursor = self._c.find({"billing_state": C.BillingState.PENDING.value, "outcome_at": {"$lt": before}}).limit(
            limit
        )
        return [_model(Attempt, d) async for d in cursor]


class MongoUploadStore:
    """Upload checkpoints."""

    def __init__(self, db: Any, indexes: MongoIndexes) -> None:
        self._c = db[Collections.CAMPAIGN_UPLOADS.value]
        self._ix = indexes

    async def create(self, session: UploadSession) -> None:
        """Store a new session."""
        await self.save(session)

    async def get(self, upload_id: str) -> UploadSession | None:
        """Read a session."""
        await self._ix.ensure()
        doc = await self._c.find_one({ID: upload_id})
        if not doc:
            return None
        doc.pop(ID)
        doc["errors"] = [tuple(e) for e in doc.get("errors") or []]
        return UploadSession(**doc)

    async def save(self, session: UploadSession) -> None:
        """Checkpoint a session."""
        await self._ix.ensure()
        document = asdict(session)
        document[ID] = document.pop("upload_id")
        document["upload_id"] = session.upload_id
        await self._c.replace_one({ID: session.upload_id}, {k: v for k, v in document.items()}, upsert=True)


class MongoDncStore:
    """`dnc_entries`: unique (tenant, phone); every query is tenant-scoped."""

    def __init__(self, db: Any, indexes: MongoIndexes) -> None:
        self._c = db[Collections.DNC_ENTRIES.value]
        self._ix = indexes

    async def add(self, tenant_id: str, phones: list[str], source: str, created_by: str | None) -> int:
        """Upsert each phone; returns how many were new."""
        await self._ix.ensure()
        fresh = 0
        for phone in phones:
            result = await self._c.update_one(
                {"tenant_id": tenant_id, "phone_e164": phone},
                {"$setOnInsert": {"source": source, "created_by": created_by}},
                upsert=True,
            )
            fresh += 1 if result.upserted_id is not None else 0
        return fresh

    async def remove(self, tenant_id: str, phones: list[str]) -> int:
        """Delete; returns how many existed."""
        await self._ix.ensure()
        result = await self._c.delete_many({"tenant_id": tenant_id, "phone_e164": {"$in": phones}})
        return int(result.deleted_count)

    async def contains(self, tenant_id: str, phone: str) -> bool:
        """Blocked for this tenant?"""
        await self._ix.ensure()
        return await self._c.find_one({"tenant_id": tenant_id, "phone_e164": phone}, {"_id": 1}) is not None

    async def list_page(self, tenant_id: str, after: str | None, limit: int) -> list[str]:
        """Phones after the cursor, ascending."""
        await self._ix.ensure()
        query: dict[str, Any] = {"tenant_id": tenant_id}
        if after:
            query["phone_e164"] = {"$gt": after}
        cursor = self._c.find(query, {"phone_e164": 1}).sort("phone_e164", ASCENDING).limit(limit)
        return [d["phone_e164"] async for d in cursor]


class MongoDailyCounter:
    """Daily call counts, one small row per (campaign, day). `take` is one atomic conditional increment."""

    def __init__(self, db: Any, ix: MongoIndexes) -> None:
        self._c = db[Collections.CAMPAIGN_DAILY_COUNTS.value]
        self._ix = ix

    async def take(self, campaign_id: str, day: str, cap: int) -> bool:
        """Increment only while below `cap`. A full day makes the upsert collide with its own row: that is "no"."""
        await self._ix.ensure()
        try:
            await self._c.update_one(
                {"campaign_id": campaign_id, "day": day, "count": {"$lt": cap}}, {"$inc": {"count": 1}}, upsert=True
            )
        except DuplicateKeyError:
            return False
        return True

    async def give_back(self, campaign_id: str, day: str) -> None:
        """Decrement, but never below zero."""
        await self._ix.ensure()
        await self._c.update_one({"campaign_id": campaign_id, "day": day, "count": {"$gt": 0}}, {"$inc": {"count": -1}})

    async def used(self, campaign_id: str, day: str) -> int:
        """Used."""
        await self._ix.ensure()
        doc = await self._c.find_one({"campaign_id": campaign_id, "day": day}, {"count": 1})
        return int(doc["count"]) if doc else 0
