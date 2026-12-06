"""Operator CLI: match existing voiceai users to console-core partner identities
by email (Phase 2 of the console-core auth/RBAC/wallet migration — see
``.claude/plans/merry-dancing-giraffe.md``).

Usage:
    .venv/bin/python voiceai/tooling/backfill_console_partner_ids.py --census
    .venv/bin/python voiceai/tooling/backfill_console_partner_ids.py --apply

``--census`` builds the console-core email index and classifies every local
user against it — no writes anywhere. ``--apply`` additionally writes
``partner_id`` (plus a role snapshot via ``AuthService._console_hierarchy_to_role``,
the same mapping the ``TALKO_CENTRAL_LOGIN`` login-time bridge already uses)
onto each matched local ``User`` row.

This is a **bridging write only**: once Phase 8 deletes the ``User``
collection entirely (full cutover, no fallback), this script and its writes
stop mattering and the script itself should be deleted.

Rules, mirroring ``backfill_upstash_to_atlas.py``:

* A user who already has a ``partner_id`` is left untouched (safe to re-run).
* An unmatched user is never silently dropped: it is counted and its email
  logged (never other PII), and the run continues.
* Console-core exposes no bulk email-lookup RPC, so the index is built via
  ``ListPartners`` then ``GetActiveUsersByPartnerId`` per partner.

Gate: Phase 8 (full cutover) must not proceed while ``--census`` reports any
unmatched **active** (non-disabled) user — treat that count as a
release-readiness metric, not just a log line. A disabled user with no
console-core match is reported separately and does not block cutover.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from voiceai.common.logger import get_logger

__all__ = ["CensusResult", "apply", "build_console_index", "census", "main"]

_LOGGER_MODULE = "tooling.backfill_console_partner_ids"


@dataclass
class CensusResult:
    """Email-match outcome for every local user. Counts and emails only —
    never partner_id/role payloads, which are not sensitive but also not
    needed for the operator-facing report."""

    already_has_partner_id: int = 0
    matched: list[str] = field(default_factory=list)  # emails
    unmatched_active: list[str] = field(default_factory=list)  # emails — the hard gate
    unmatched_disabled: list[str] = field(default_factory=list)  # emails — informational only


async def build_console_index(auth_client: Any) -> dict[str, dict[str, Any]]:
    """``email -> {partner_id, user_id, role_hierarchy}`` across every console-core partner.

    No bulk email-lookup RPC exists on console-core's side, so this is
    ``ListPartners`` then ``GetActiveUsersByPartnerId`` per partner —
    O(partners), run once per ``--census``/``--apply`` invocation.
    """
    index: dict[str, dict[str, Any]] = {}
    partners = await auth_client.list_partners()
    for partner in partners:
        users = await auth_client.get_active_users_by_partner_id(partner["partner_id"])
        for u in users:
            email = (u.get("email") or "").strip().lower()
            if not email:
                continue
            index[email] = {
                "partner_id": partner["partner_id"],
                "user_id": u["user_id"],
                "role_hierarchy": u["role_hierarchy"],
            }
    return index


async def census(auth_store: Any, auth_client: Any) -> CensusResult:
    """Build the console-core index and classify every local user against it.

    Writes nothing — safe to run against production at any time.
    """
    logger = get_logger(_LOGGER_MODULE)
    index = await build_console_index(auth_client)
    result = CensusResult()
    for user in await auth_store.list_users():
        if user.partner_id:
            result.already_has_partner_id += 1
            continue
        hit = index.get(user.email.strip().lower())
        if hit is not None:
            result.matched.append(user.email)
            continue
        if user.disabled:
            result.unmatched_disabled.append(user.email)
        else:
            result.unmatched_active.append(user.email)
            logger.warning("unmatched active user: %s", user.email)
    return result


async def apply(auth_store: Any, auth_client: Any) -> CensusResult:
    """Census, then write ``partner_id`` + a role snapshot onto every matched user.

    Reuses ``AuthService._console_hierarchy_to_role`` — the same mapping the
    login-time ``TALKO_CENTRAL_LOGIN`` bridge already applies — so a user
    backfilled here and one who simply logs in before this script runs end
    up with an equivalent role.
    """
    from voiceai.modules.auth.service import AuthService

    logger = get_logger(_LOGGER_MODULE)
    index = await build_console_index(auth_client)
    result = CensusResult()
    for user in await auth_store.list_users():
        if user.partner_id:
            result.already_has_partner_id += 1
            continue
        hit = index.get(user.email.strip().lower())
        if hit is None:
            if user.disabled:
                result.unmatched_disabled.append(user.email)
            else:
                result.unmatched_active.append(user.email)
                logger.warning("unmatched active user: %s", user.email)
            continue
        user.partner_id = hit["partner_id"]
        user.role = AuthService._console_hierarchy_to_role(hit["role_hierarchy"])
        await auth_store.save_user(user)
        result.matched.append(user.email)
    return result


def _print_report(result: CensusResult, *, wrote: bool) -> None:
    verb = "Backfilled" if wrote else "Would backfill"
    print(f"already had partner_id: {result.already_has_partner_id}")
    print(f"{verb}: {len(result.matched)}")
    print(f"unmatched (disabled, informational only): {len(result.unmatched_disabled)}")
    print(f"unmatched (ACTIVE — blocks Phase 8 cutover): {len(result.unmatched_active)}")
    for email in result.unmatched_active:
        print(f"  - {email}")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Match voiceai users to console-core partner identities by email (Phase 2)."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--census", action="store_true", help="Report match counts; write nothing.")
    group.add_argument("--apply", action="store_true", help="Write partner_id + role onto matched users.")
    return parser.parse_args(argv)


def _default_container() -> Any:
    from voiceai.core.container import build_container
    from voiceai.core.environment import load_environment

    return build_container(load_environment())


async def _run(args: argparse.Namespace, container_factory: Callable[[], Any]) -> int:
    from voiceai.grpc_client.client_services.auth_service_client import get_talko_auth_service_client

    container = container_factory()
    try:
        auth_store = container.auth_store()
        auth_client = get_talko_auth_service_client()
        result = await (apply(auth_store, auth_client) if args.apply else census(auth_store, auth_client))
        _print_report(result, wrote=args.apply)
        return 1 if result.unmatched_active else 0
    finally:
        from voiceai.core.container import aclose_container

        await aclose_container(container)


def main(argv: Sequence[str] | None = None, *, container_factory: Callable[[], Any] = _default_container) -> int:
    """CLI entry point; returns the process exit code (non-zero when any
    unmatched active user remains — scriptable as a release gate)."""
    return asyncio.run(_run(_parse_args(argv), container_factory))


if __name__ == "__main__":  # pragma: no cover - operator entry
    sys.exit(main())
