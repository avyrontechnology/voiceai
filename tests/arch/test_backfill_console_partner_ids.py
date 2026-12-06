"""Console-identity backfill (Phase 2 of the console-core migration — see
``.claude/plans/merry-dancing-giraffe.md``): email-match census/apply, never
silently drops an unmatched user.
"""

from __future__ import annotations

from typing import Any

import pytest

from voiceai.modules.auth.models.user import User
from voiceai.tooling.backfill_console_partner_ids import (
    apply,
    build_console_index,
    census,
)


def _user(email: str, *, partner_id: str | None = None, disabled: bool = False) -> User:
    return User(
        user_id=email,
        email=email,
        password_hash="legacy",
        partner_id=partner_id,
        disabled=disabled,
    )


class FakeAuthStore:
    """In-memory stand-in for MongoAuthStore's user slice."""

    def __init__(self, users: list[User]) -> None:
        self._users = {u.user_id: u for u in users}
        self.saved: list[User] = []

    async def list_users(self) -> list[User]:
        return list(self._users.values())

    async def save_user(self, user: User) -> None:
        self._users[user.user_id] = user
        self.saved.append(user)


class FakeAuthClient:
    """In-memory stand-in for TalkoAuthServiceClient's directory reads."""

    def __init__(self, partners: list[dict[str, Any]], users_by_partner: dict[str, list[dict[str, Any]]]) -> None:
        self._partners = partners
        self._users_by_partner = users_by_partner

    async def list_partners(self) -> list[dict[str, Any]]:
        return self._partners

    async def get_active_users_by_partner_id(self, partner_id: str) -> list[dict[str, Any]]:
        return self._users_by_partner.get(partner_id, [])


@pytest.mark.asyncio
class TestBuildConsoleIndex:
    async def test_keys_by_lowercased_email(self):
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            users_by_partner={
                "p-1": [{"user_id": "u-1", "email": "Ada@Example.com", "role_hierarchy": 2}],
            },
        )
        index = await build_console_index(client)
        assert index == {"ada@example.com": {"partner_id": "p-1", "user_id": "u-1", "role_hierarchy": 2}}

    async def test_skips_users_with_no_email(self):
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            users_by_partner={"p-1": [{"user_id": "u-1", "email": "", "role_hierarchy": 2}]},
        )
        index = await build_console_index(client)
        assert index == {}


@pytest.mark.asyncio
class TestCensus:
    async def test_matches_by_email(self):
        store = FakeAuthStore([_user("ada@example.com")])
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            users_by_partner={"p-1": [{"user_id": "u-1", "email": "ada@example.com", "role_hierarchy": 2}]},
        )
        result = await census(store, client)
        assert result.matched == ["ada@example.com"]
        assert result.unmatched_active == []
        assert result.already_has_partner_id == 0

    async def test_already_backfilled_user_is_not_recounted_as_matched(self):
        store = FakeAuthStore([_user("ada@example.com", partner_id="p-1")])
        client = FakeAuthClient(partners=[], users_by_partner={})
        result = await census(store, client)
        assert result.already_has_partner_id == 1
        assert result.matched == []

    async def test_unmatched_active_user_is_reported(self):
        store = FakeAuthStore([_user("orphan@example.com")])
        client = FakeAuthClient(partners=[], users_by_partner={})
        result = await census(store, client)
        assert result.unmatched_active == ["orphan@example.com"]
        assert result.unmatched_disabled == []

    async def test_unmatched_disabled_user_does_not_block_the_gate(self):
        store = FakeAuthStore([_user("dormant@example.com", disabled=True)])
        client = FakeAuthClient(partners=[], users_by_partner={})
        result = await census(store, client)
        assert result.unmatched_disabled == ["dormant@example.com"]
        assert result.unmatched_active == []

    async def test_writes_nothing(self):
        store = FakeAuthStore([_user("ada@example.com")])
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            users_by_partner={"p-1": [{"user_id": "u-1", "email": "ada@example.com", "role_hierarchy": 2}]},
        )
        await census(store, client)
        assert store.saved == []


@pytest.mark.asyncio
class TestApply:
    async def test_writes_partner_id_and_mapped_role(self):
        store = FakeAuthStore([_user("ada@example.com")])
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            # hierarchy 0 -> owner, per AuthService._console_hierarchy_to_role
            users_by_partner={"p-1": [{"user_id": "u-1", "email": "ada@example.com", "role_hierarchy": 0}]},
        )
        result = await apply(store, client)
        assert result.matched == ["ada@example.com"]
        assert len(store.saved) == 1
        saved = store.saved[0]
        assert saved.partner_id == "p-1"
        assert saved.role == "owner"

    async def test_already_backfilled_user_is_untouched(self):
        store = FakeAuthStore([_user("ada@example.com", partner_id="p-existing")])
        client = FakeAuthClient(
            partners=[{"partner_id": "p-1", "name": "Acme", "is_active": True}],
            users_by_partner={"p-1": [{"user_id": "u-1", "email": "ada@example.com", "role_hierarchy": 0}]},
        )
        result = await apply(store, client)
        assert result.already_has_partner_id == 1
        assert store.saved == []  # re-run safe: never overwrites an existing partner_id

    async def test_unmatched_user_is_quarantined_not_dropped(self):
        store = FakeAuthStore([_user("orphan@example.com")])
        client = FakeAuthClient(partners=[], users_by_partner={})
        result = await apply(store, client)
        assert result.unmatched_active == ["orphan@example.com"]
        assert store.saved == []
