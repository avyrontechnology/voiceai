"""Operator CLI: move legacy shared-tenant data to one partner's tenant (spec 0083).

Before spec 0083 every console-provisioned user shared the `default` tenant, so
all agents, calls, campaigns, etc. live under it. Once partners get their own
tenants that data is visible to nobody new; the operator decides which partner
owns it and moves it with this tool.

Usage:
    .venv/bin/python -m voiceai.tooling.reassign_default_tenant --partner-id <uuid>
    .venv/bin/python -m voiceai.tooling.reassign_default_tenant --partner-id <uuid> --apply

Dry-run (counts only, no writes) unless `--apply`. The destination tenant must
already exist (the partner has logged in at least once). Identity collections
(users, sessions, tenants, ...) are never touched. Idempotent: a second run
finds nothing left to move.

TODO(spec-0083): delete after the one-time move.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import Any, Final

from voiceai.common.constants import DEFAULT_TENANT_ID
from voiceai.common.logger import get_logger
from voiceai.tooling.backfill_tenant_id import DEFAULT_STAMPED_COLLECTIONS

__all__ = ["DATA_COLLECTIONS", "main", "reassign"]

_LOGGER_MODULE = "tooling.reassign_default_tenant"

#: Identity / shared-catalog collections that must never be re-owned.
_EXCLUDED: Final[frozenset[str]] = frozenset(
    {"tenants", "organizations", "teams", "memberships", "provider_catalog", "agent_templates"}
)

#: Tenant-scoped data collections eligible for the move.
DATA_COLLECTIONS: Final[tuple[str, ...]] = tuple(c for c in DEFAULT_STAMPED_COLLECTIONS if c not in _EXCLUDED)


def reassign(db: Any, source_ids: Sequence[str], dest_tenant_id: str, *, apply: bool) -> dict[str, int]:
    """Count (and with `apply`, move) rows from `source_ids` tenants to `dest_tenant_id`.

    Args:
        db: A pymongo-style database (`db[name].count_documents / update_many`).
        source_ids: Tenant ids to move away from (`"default"` and its hex).
        dest_tenant_id: Destination tenant hex.
        apply: Write the change; otherwise count only.

    Returns:
        Collection name → number of matching rows (moved when `apply`).
    """
    flt = {"tenant_id": {"$in": list(source_ids)}}
    result: dict[str, int] = {}
    for name in DATA_COLLECTIONS:
        count = int(db[name].count_documents(flt))
        if count and apply:
            db[name].update_many(flt, {"$set": {"tenant_id": dest_tenant_id}})
        result[name] = count
    return result


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--partner-id", required=True, help="Console partner UUID that should own the data")
    parser.add_argument("--apply", action="store_true", help="Write the change (default: dry-run)")
    args = parser.parse_args(argv)

    from pymongo import MongoClient

    from voiceai.core.environment import get_environment

    logger = get_logger(_LOGGER_MODULE)
    env = get_environment()
    db: Any = MongoClient(env.db_url_effective)[env.db_name]
    dest = db["tenants"].find_one({"slug": args.partner_id.strip().lower(), "is_active": {"$ne": False}})
    if dest is None:
        logger.error("destination tenant for partner %s not found; the partner must log in first", args.partner_id)
        return 2
    default = db["tenants"].find_one({"slug": DEFAULT_TENANT_ID})
    sources = [DEFAULT_TENANT_ID] + ([default["tenant_id"]] if default else [])
    counts = reassign(db, sources, dest["tenant_id"], apply=args.apply)
    for name, count in counts.items():
        if count:
            logger.info("%s: %d row(s) %s", name, count, "moved" if args.apply else "would move")
    logger.info("total %d row(s); %s", sum(counts.values()), "APPLIED" if args.apply else "dry-run (no writes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
