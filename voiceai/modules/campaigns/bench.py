"""Synthetic benchmark ladder (spec 0084): `python -m voiceai.modules.campaigns.bench --rungs 10000,100000`.

Runs ingest -> sharded multi-replica dialing -> optional mid-run replica crash -> invariant checks against
`FakeTrunk`. A rung is "passed" only if every invariant holds; throughput numbers are reported, never asserted,
because they depend on the store (memory here, Mongo/Redis in a real environment via `--mongo-url`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import resource
import sys
import time
from typing import Any

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import (
    AllowAll,
    FakeTrunk,
    ManualClock,
    MemoryAttemptStore,
    MemoryCampaignStore,
    MemoryLeaseStore,
    MemoryRecipientStore,
    SequentialIds,
)
from voiceai.modules.campaigns.core.ingest import parse_chunk
from voiceai.modules.campaigns.models import Campaign
from voiceai.modules.campaigns.utils import new_recipient
from voiceai.modules.campaigns.worker.dialer import STEP_RESERVED, Dialer
from voiceai.modules.campaigns.worker.loop import WorkerLoop

FIRST_PHONE = 6_000_000_000
KB_PER_MB = 1024
MAX_TICKS_FACTOR = 4


class Crash(BaseException):
    """Simulated kill -9 (not an Exception, so nothing in the pipeline can swallow it)."""


def csv_chunks(n: int, chunk_rows: int) -> Any:
    """Yield CSV text in `chunk_rows`-row pieces; the first piece carries the header."""
    for start in range(0, n, chunk_rows):
        rows = "".join(f"{FIRST_PHONE + i},name{i}\n" for i in range(start, min(start + chunk_rows, n)))
        yield ("phone,name\n" + rows) if start == 0 else rows


async def build_stores(mongo_url: str | None) -> tuple[Any, Any, Any]:
    """Memory stores, or Mongo stores (fresh database) when a URL is given."""
    if not mongo_url:
        return MemoryCampaignStore(), MemoryRecipientStore(), MemoryAttemptStore()
    from motor.motor_asyncio import AsyncIOMotorClient

    from voiceai.modules.campaigns.adapters import mongo as G

    db: Any = AsyncIOMotorClient(mongo_url)["campaigns_bench"]
    for name in await db.list_collection_names():
        await db.drop_collection(name)
    ix = G.MongoIndexes(db)
    return G.MongoCampaignStore(db, ix), G.MongoRecipientStore(db, ix), G.MongoAttemptStore(db, ix)


async def run_rung(
    n: int, *, shards: int = 64, replicas: int = 4, batch: int = 200, kills: int = 0, mongo_url: str | None = None
) -> dict[str, Any]:
    """Run one rung and return its report; `report['passed']` is the invariant verdict."""
    clock, ids, trunk, stub = ManualClock(), SequentialIds("b"), FakeTrunk(), AllowAll()
    campaigns, recipients, attempts = await build_stores(mongo_url)
    leases = MemoryLeaseStore(clock)
    campaign = Campaign(
        campaign_id="bench",
        tenant_id="t",
        partner_id="p-1",
        status=C.CampaignStatus.RUNNING,
        shards=shards,
        max_concurrency=batch,
    )
    await campaigns.insert(campaign)

    started = time.perf_counter()
    header: list[str] | None
    header, carry, line, accepted = None, "", 0, 0
    for piece in csv_chunks(n, C.INGEST_CHUNK_ROWS):
        parsed = parse_chunk(carry + piece, header, line, final=False)
        carry, header, line = parsed.carry, parsed.header, parsed.next_line
        for phone, variables, _meta in parsed.rows:
            accepted += await recipients.add(new_recipient(campaign, phone, variables, ids), clock.now())
    parsed = parse_chunk(carry, header, line, final=True)
    for phone, variables, _meta in parsed.rows:
        accepted += await recipients.add(new_recipient(campaign, phone, variables, ids), clock.now())
    ingest_s = time.perf_counter() - started

    crash_after = [int(n * (k + 1) / (kills + 1)) for k in range(kills)]
    state = {"crashed": 0, "armed": False}

    async def fault(step: str) -> None:
        if state["armed"] and step == STEP_RESERVED:
            state["armed"] = False
            raise Crash

    def make(owner: str) -> WorkerLoop:
        dialer = Dialer(campaigns, recipients, attempts, trunk, stub, stub, clock, ids, fault)
        return WorkerLoop(owner, campaigns, recipients, dialer, leases, clock, ids, batch)

    loops = [make(f"w{i}") for i in range(replicas)]
    serial = replicas
    started = time.perf_counter()
    ticks, dispatched = 0, 0
    while ticks < max(10, (n // batch) * MAX_TICKS_FACTOR + 1000):
        if crash_after and len(trunk.calls) >= crash_after[0]:
            crash_after.pop(0)
            state["armed"] = True
        moved = 0
        for index, loop in enumerate(list(loops)):
            try:
                moved += await loop.tick()
            except Crash:
                state["crashed"] += 1
                loops[index] = make(f"w{serial}")  # the killed replica is gone; a fresh one replaces it
                serial += 1
                clock.advance(C.DIAL_GRACE_SECONDS + C.LEASE_TTL_SECONDS + C.SHARD_LEASE_TTL_SECONDS + 1)
        ticks += 1
        dispatched += moved
        if not moved:
            # The fake carrier never reports back, so let calls reach their give-up deadline too.
            clock.advance(
                C.DIAL_GRACE_SECONDS
                + C.LEASE_TTL_SECONDS
                + C.SHARD_LEASE_TTL_SECONDS
                + C.GIVE_UP_AFTER_MINUTES * 60
                + 1
            )
            open_rows = await recipients.count_by_status("bench")
            if not any(
                open_rows.get(x)
                for x in (
                    C.RecipientStatus.PENDING,
                    C.RecipientStatus.LEASED,
                    C.RecipientStatus.DIALING,
                    C.RecipientStatus.AWAITING_OUTCOME,
                )
            ):
                break
    dial_s = time.perf_counter() - started

    counts = await recipients.count_by_status("bench")
    placed = len(trunk.calls)
    final = await campaigns.get("bench")
    checks = {
        "all_ingested": accepted == n,
        "no_attempt_placed_twice": placed == len(set(trunk.calls)),
        "nothing_stuck": not any(
            s in counts for s in (C.RecipientStatus.PENDING, C.RecipientStatus.LEASED, C.RecipientStatus.DIALING)
        ),
        "counts_sum_to_total": sum(counts.values()) == n,
        "counters_match_ground_truth": counts == await recipients.exact_counts("bench"),
        "placed_plus_lost_equals_total": placed + state["crashed"] == n,
        "campaign_completed": final is not None and final.status == C.CampaignStatus.COMPLETED,
    }
    return {
        "rung": n,
        "replicas": replicas,
        "shards": shards,
        "store": "mongo" if mongo_url else "memory",
        "crashes_injected": state["crashed"],
        "ingest_rows_per_s": round(n / ingest_s) if ingest_s else None,
        "dial_per_s": round(placed / dial_s) if dial_s else None,
        "ticks": ticks,
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / KB_PER_MB),
        "counts": {k.value: v for k, v in counts.items()},
        "checks": checks,
        "passed": all(checks.values()),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI: exit 0 only when every requested rung passes all invariants."""
    ap = argparse.ArgumentParser(prog="campaigns-bench")
    ap.add_argument("--rungs", default="10000", help="comma-separated recipient counts")
    ap.add_argument("--replicas", type=int, default=4)
    ap.add_argument("--shards", type=int, default=C.DEFAULT_SHARDS)
    ap.add_argument("--batch", type=int, default=C.DEFAULT_CLAIM_BATCH)
    ap.add_argument("--kills", type=int, default=2, help="replica crashes injected mid-run")
    ap.add_argument("--mongo-url", default=None, help="run against real Mongo instead of memory")
    args = ap.parse_args(argv)
    ok = True
    for rung in (int(x) for x in args.rungs.split(",")):
        report = asyncio.run(
            run_rung(
                rung,
                shards=args.shards,
                replicas=args.replicas,
                batch=args.batch,
                kills=args.kills,
                mongo_url=args.mongo_url,
            )
        )
        sys.stdout.write(json.dumps(report) + "\n")
        ok = ok and report["passed"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
