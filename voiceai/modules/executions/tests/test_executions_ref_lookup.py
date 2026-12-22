"""Lookup of calls by campaign attempt id (spec 0103): same answers as before, found without reading everything."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from voiceai.common.tenancy import TenantContext, bind_tenant
from voiceai.core.container import _scoped_collection
from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.modules.executions.indexes import EXTERNAL_REF_INDEX, EXTERNAL_REF_INDEX_NAME, ExecutionIndexes
from voiceai.modules.executions.models import Execution, ExecutionStatus
from voiceai.modules.executions.repository import ExecutionRepository
from voiceai.modules.executions.service import ExecutionsService

pytestmark = pytest.mark.asyncio

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _call(call_id: str, ref: str | None, minutes: int = 0, agent: str = "agent-1") -> Execution:
    call = Execution(id=call_id, agent_id=agent, to_number="+15550001111", status=ExecutionStatus.COMPLETED)
    call.external_ref = ref
    call.started_at = BASE + timedelta(minutes=minutes)
    call.duration_s = 10.0
    return call


def _tenant(tenant: str):
    return bind_tenant(TenantContext(tenant_id=tenant, request_id="r"))


def _scoped(db: InMemoryDatabase, indexes: Any = None) -> ExecutionRepository:
    return ExecutionRepository(_scoped_collection(db, Collections.PLATFORM_EXECUTIONS, Execution), indexes)


def _legacy(db: InMemoryDatabase, tenant: str, call_id: str, agent: str = "agent-1") -> None:
    """A pre-0080 row: the call nested in a `payload` envelope, as production still holds 210 of them."""
    db.collections.setdefault(Collections.PLATFORM_EXECUTIONS.value, {})[call_id] = {
        "id": call_id,
        "tenant_id": tenant,
        "is_active": True,
        "payload": {"execution_id": call_id, "agent_id": agent, "to_number": "+15550002222", "status": "completed"},
    }


async def _seed(db: InMemoryDatabase) -> None:
    with _tenant("tenant-a"):
        repo = _scoped(db)
        await repo.create(_call("flat-1", "att-1", 5))
        await repo.create(_call("flat-2", "att-2", 10))
        await repo.create(_call("flat-3", None, 15))
    _legacy(db, "tenant-a", "old-1")
    _legacy(db, "tenant-a", "old-2", agent="agent-2")
    with _tenant("tenant-b"):
        await _scoped(db).create(_call("b-1", "att-1", 1))  # another tenant, same attempt id


async def test_the_unfiltered_list_still_returns_legacy_and_flat_rows_newest_first() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        listed = await _scoped(db).list_all()
    assert {c.id for c in listed} == {"flat-1", "flat-2", "flat-3", "old-1", "old-2"}
    assert [c.id for c in listed if c.id.startswith("flat")] == ["flat-3", "flat-2", "flat-1"]


async def test_stats_and_latency_over_a_mixed_collection_are_unchanged() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        service = ExecutionsService(_scoped(db))
        assert (await service.stats()).total == 5
        assert (await service.stats(agent_id="agent-2")).total == 1
        assert (await service.latency()).count == 0


async def test_other_filters_without_a_reference_behave_as_before() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        repo = _scoped(db)
        assert {c.id for c in await repo.list_all(agent_id="agent-2")} == {"old-2"}
        assert {c.id for c in await repo.list_all(status="completed")} == {
            "flat-1",
            "flat-2",
            "flat-3",
            "old-1",
            "old-2",
        }


async def test_one_reference_finds_only_its_own_call() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        found = await _scoped(db).list_all(external_refs=["att-1"])
    assert [c.id for c in found] == ["flat-1"]


async def test_several_references_return_every_match_newest_first_and_ignore_repeats() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        found = await _scoped(db).list_all(external_refs=["att-1", "att-2", "att-1", "missing"])
    assert [c.id for c in found] == ["flat-2", "flat-1"]


async def test_an_empty_or_unknown_reference_list_finds_nothing_and_never_everything() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        repo = _scoped(db)
        assert await repo.list_all(external_refs=[]) == []
        assert await repo.list_all(external_refs=["nope"]) == []


async def test_the_same_attempt_id_in_another_tenant_is_never_returned() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-b"):
        mine = await _scoped(db).list_all(external_refs=["att-1"])
        assert [c.id for c in mine] == ["b-1"]
        assert await _scoped(db).list_all(external_refs=["att-2"]) == []


async def test_a_reference_lookup_still_applies_the_other_filters() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    with _tenant("tenant-a"):
        repo = _scoped(db)
        assert [c.id for c in await repo.list_all(external_refs=["att-1"], agent_id="agent-1")] == ["flat-1"]
        assert await repo.list_all(external_refs=["att-1"], agent_id="agent-2") == []


async def test_a_soft_deleted_call_is_not_found_by_reference() -> None:
    db = InMemoryDatabase()
    await _seed(db)
    db.collections[Collections.PLATFORM_EXECUTIONS.value]["flat-1"]["is_active"] = False
    with _tenant("tenant-a"):
        assert await _scoped(db).list_all(external_refs=["att-1"]) == []


class _Indexes:
    def __init__(self) -> None:
        self.calls = 0

    async def ensure(self) -> None:
        self.calls += 1


async def test_the_index_is_ensured_before_a_reference_lookup_and_not_for_the_plain_list() -> None:
    db, indexes = InMemoryDatabase(), _Indexes()
    await _seed(db)
    with _tenant("tenant-a"):
        repo = _scoped(db, indexes)
        await repo.list_all()
        assert indexes.calls == 0
        await repo.list_all(external_refs=["att-1"])
        assert indexes.calls == 1


class _FakeCollection:
    def __init__(self) -> None:
        self.created: list[tuple[Any, dict[str, Any]]] = []

    async def create_index(self, keys: Any, **kwargs: Any) -> str:
        self.created.append((keys, kwargs))
        return kwargs["name"]


class _FakeMongo:
    def __init__(self) -> None:
        self.collection = _FakeCollection()

    def __getitem__(self, name: str) -> _FakeCollection:
        assert name == Collections.PLATFORM_EXECUTIONS.value
        return self.collection


async def test_the_index_is_tenant_then_reference_not_unique_and_created_once_per_process() -> None:
    db = _FakeMongo()
    indexes = ExecutionIndexes(db)
    await indexes.ensure()
    await indexes.ensure()
    assert db.collection.created == [(EXTERNAL_REF_INDEX, {"name": EXTERNAL_REF_INDEX_NAME})]
    assert EXTERNAL_REF_INDEX == [("tenant_id", 1), ("external_ref", 1)]
    assert "unique" not in db.collection.created[0][1]
