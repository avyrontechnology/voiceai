"""Indexes the executions lookups rely on (spec 0103).

Created once per process, before the first indexed read, and never assumed present. Safe to repeat and
safe from several processes: creating an index that already exists is a no-op on the server.
"""

from __future__ import annotations

from typing import Any

from voiceai.database.constants import Collections

#: A campaign attempt finds its call by `(tenant_id, external_ref)`. Not unique: a retried dial may in
#: principle leave two records, and an index must never be the reason a call record cannot be saved.
EXTERNAL_REF_INDEX = [("tenant_id", 1), ("external_ref", 1)]
EXTERNAL_REF_INDEX_NAME = "tenant_external_ref"

_ENSURED: set[int] = set()


class ExecutionIndexes:
    """Creates the executions indexes on a motor database handle."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def ensure(self) -> None:
        """Idempotently create every index; a process that already did does nothing."""
        if id(self._db) in _ENSURED:
            return
        collection = self._db[Collections.PLATFORM_EXECUTIONS.value]
        await collection.create_index(EXTERNAL_REF_INDEX, name=EXTERNAL_REF_INDEX_NAME)
        _ENSURED.add(id(self._db))
