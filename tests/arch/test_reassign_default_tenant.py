"""Spec 0083: reassign tool moves only data collections, dry-run by default."""

from __future__ import annotations

from voiceai.tooling.reassign_default_tenant import DATA_COLLECTIONS, reassign


class _Coll:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def count_documents(self, flt: dict) -> int:
        ids = flt["tenant_id"]["$in"]
        return sum(1 for r in self.rows if r["tenant_id"] in ids)

    def update_many(self, flt: dict, upd: dict) -> None:
        ids = flt["tenant_id"]["$in"]
        for r in self.rows:
            if r["tenant_id"] in ids:
                r.update(upd["$set"])


class _Db(dict[str, _Coll]):
    def __missing__(self, key: str) -> _Coll:
        coll = _Coll([])
        self[key] = coll
        return coll


def _db() -> _Db:
    db = _Db()
    db["agents"] = _Coll([{"tenant_id": "default"}, {"tenant_id": "hexdef"}, {"tenant_id": "other"}])
    db["tenants"] = _Coll([{"tenant_id": "default"}])
    return db


def test_dry_run_counts_without_writing() -> None:
    db = _db()
    out = reassign(db, ["default", "hexdef"], "newhex", apply=False)
    assert out["agents"] == 2
    assert [r["tenant_id"] for r in db["agents"].rows] == ["default", "hexdef", "other"]


def test_apply_moves_only_source_tenants_and_is_idempotent() -> None:
    db = _db()
    reassign(db, ["default", "hexdef"], "newhex", apply=True)
    assert [r["tenant_id"] for r in db["agents"].rows] == ["newhex", "newhex", "other"]
    assert reassign(db, ["default", "hexdef"], "newhex", apply=True)["agents"] == 0


def test_identity_collections_are_never_touched() -> None:
    db = _db()
    assert "tenants" not in DATA_COLLECTIONS
    reassign(db, ["default"], "newhex", apply=True)
    assert db["tenants"].rows == [{"tenant_id": "default"}]
