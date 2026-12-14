"""Wallet service behavior: singleton balance, top-ups with ledger, templates (T5).

Drives the REAL `WalletService` over `MongoWalletRepository` on in-memory
collections (rule 9 — production swaps in motor behind the same protocol).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from voiceai.common.tenancy import TenantContext, bind_tenant
from voiceai.core.db import InMemoryDatabase
from voiceai.database.constants import Collections
from voiceai.database.repository import InMemoryRepository
from voiceai.modules.wallet.errors import TemplateNotFoundError
from voiceai.modules.wallet.models import LedgerEntry, StoredTemplate, Wallet
from voiceai.modules.wallet.repository import MongoWalletRepository
from voiceai.modules.wallet.schemas import WalletContract
from voiceai.modules.wallet.service import WalletService


class FakeConsoleWalletClient:
    """Stands in for WalletServiceClient: records the partner_ids it was asked for."""

    def __init__(self, *, wallets: list[dict] | None = None):
        self._wallets = wallets if wallets is not None else []
        self.requested_partner_ids: list[list[str]] = []

    async def get_wallets_by_partner_ids(self, partner_ids: list) -> list[dict]:
        self.requested_partner_ids.append(list(partner_ids))
        return self._wallets


def _service() -> WalletService:
    """Build the service over fresh in-memory collections.

    ``console_wallet_client`` is now required (``get_wallet()`` always
    delegates to console-core as of the Phase D cutover) — a
    ``FakeConsoleWalletClient`` with no wallets is enough for the tests
    using this helper, which exercise top-up/ledger/templates, not balance
    delegation itself (that's ``TestConsoleWalletBalance``).
    """
    database = InMemoryDatabase()
    return WalletService(
        MongoWalletRepository(
            InMemoryRepository(database, Collections.WALLETS, Wallet),
            InMemoryRepository(database, Collections.LEDGER, LedgerEntry),
            InMemoryRepository(database, Collections.AGENT_TEMPLATES, StoredTemplate),
        ),
        FakeConsoleWalletClient(),
    )


async def _service_with_templates() -> WalletService:
    """Build the service with two stored seed templates."""
    database = InMemoryDatabase()
    templates = InMemoryRepository(database, Collections.AGENT_TEMPLATES, StoredTemplate)
    for row in (
        StoredTemplate(template_id="tmpl-a", name="A", industry="x", description="d", languages=["en"]),
        StoredTemplate(template_id="tmpl-b", name="B", industry="y", description="e", languages=["en", "hi"]),
    ):
        row.id = row.template_id
        await templates.insert(row)
    return WalletService(
        MongoWalletRepository(
            InMemoryRepository(database, Collections.WALLETS, Wallet),
            InMemoryRepository(database, Collections.LEDGER, LedgerEntry),
            templates,
        ),
        FakeConsoleWalletClient(),
    )


async def test_topup_adds_balance_records_ledger_and_touches() -> None:
    """Top-up math, ledger row, and audit stamp land together."""
    service = _service()
    before = await service._repository.get_wallet()  # local singleton; get_wallet() now always reads console-core

    wallet = await service.topup_wallet(WalletContract.TopUpRequest(amount_credits=25.0, reason="test"))

    assert wallet.balance_credits == 25.0
    assert wallet.updated_at >= before.updated_at
    entries = await service.list_ledger()
    assert len(entries) == 1
    assert (entries[0].type, entries[0].amount_credits) == ("topup", 25.0)


async def test_topup_rejects_non_positive_amounts() -> None:
    """DTO validation holds at the boundary (the service never sees bad math)."""
    with pytest.raises(ValidationError):
        WalletContract.TopUpRequest.model_validate({"amount_credits": 0})
    with pytest.raises(ValidationError):
        WalletContract.TopUpRequest.model_validate({"amount_credits": -5})


async def test_ledger_filters_by_type_and_limit() -> None:
    """Type filter and limit bound the audit read."""
    service = _service()
    await service.topup_wallet(WalletContract.TopUpRequest(amount_credits=10.0))

    assert len(await service.list_ledger(limit=1)) == 1
    assert await service.list_ledger(entry_type="debit") == []
    assert len(await service.list_ledger(entry_type="topup")) == 1


async def test_templates_list_get_import_and_404() -> None:
    """Stored rows list, read full, import payloads, and miss with 404."""
    service = await _service_with_templates()

    summaries = await service.list_templates()
    assert [s.template_id for s in summaries] == ["tmpl-a", "tmpl-b"]
    first = await service.get_template("tmpl-a")
    assert first.name == "A" and first.agent_payload == {}

    imported = await service.import_template("tmpl-b")
    assert set(imported) == {"agent_payload"}
    with pytest.raises(TemplateNotFoundError):
        await service.get_template("no-such-template")


class TestConsoleWalletBalance:
    """Phase 5 of the console-core migration: balance reads always delegate
    to console-core (unconditional as of the Phase D cutover)."""

    async def test_console_client_wired_reads_console_balance(self) -> None:
        console_client = FakeConsoleWalletClient(
            wallets=[{"id": "w-1", "partner_id": "p-1", "balance": 42.5, "currency": "INR"}]
        )
        service = WalletService(
            MongoWalletRepository(
                InMemoryRepository(InMemoryDatabase(), Collections.WALLETS, Wallet),
                InMemoryRepository(InMemoryDatabase(), Collections.LEDGER, LedgerEntry),
                InMemoryRepository(InMemoryDatabase(), Collections.AGENT_TEMPLATES, StoredTemplate),
            ),
            console_client,
        )

        with bind_tenant(TenantContext(tenant_id="p-1", request_id="req-1")):
            wallet = await service.get_wallet()

        assert wallet.id == "w-1"
        assert wallet.balance_credits == 42.5
        assert wallet.currency == "INR"
        assert console_client.requested_partner_ids == [["p-1"]]

    async def test_console_client_queries_the_ambient_tenant_not_a_fixed_one(self) -> None:
        console_client = FakeConsoleWalletClient(
            wallets=[{"id": "w-2", "partner_id": "p-2", "balance": 7.0, "currency": "USD"}]
        )
        service = WalletService(
            MongoWalletRepository(
                InMemoryRepository(InMemoryDatabase(), Collections.WALLETS, Wallet),
                InMemoryRepository(InMemoryDatabase(), Collections.LEDGER, LedgerEntry),
                InMemoryRepository(InMemoryDatabase(), Collections.AGENT_TEMPLATES, StoredTemplate),
            ),
            console_client,
        )

        with bind_tenant(TenantContext(tenant_id="p-2", request_id="req-1")):
            await service.get_wallet()

        assert console_client.requested_partner_ids == [["p-2"]]

    async def test_unprovisioned_partner_wallet_fails_open_to_zero(self) -> None:
        """No row for this partner yet: a legitimate state, not a transport error."""
        console_client = FakeConsoleWalletClient(wallets=[])
        service = WalletService(
            MongoWalletRepository(
                InMemoryRepository(InMemoryDatabase(), Collections.WALLETS, Wallet),
                InMemoryRepository(InMemoryDatabase(), Collections.LEDGER, LedgerEntry),
                InMemoryRepository(InMemoryDatabase(), Collections.AGENT_TEMPLATES, StoredTemplate),
            ),
            console_client,
        )

        with bind_tenant(TenantContext(tenant_id="p-3", request_id="req-1")):
            wallet = await service.get_wallet()

        assert wallet.balance_credits == 0.0

    async def test_console_client_wired_without_bound_tenant_raises(self) -> None:
        """No ambient tenant bound: same hard failure as every other ambient-tenant read."""
        from voiceai.common.errors import TenantNotBoundError

        console_client = FakeConsoleWalletClient(wallets=[])
        service = WalletService(
            MongoWalletRepository(
                InMemoryRepository(InMemoryDatabase(), Collections.WALLETS, Wallet),
                InMemoryRepository(InMemoryDatabase(), Collections.LEDGER, LedgerEntry),
                InMemoryRepository(InMemoryDatabase(), Collections.AGENT_TEMPLATES, StoredTemplate),
            ),
            console_client,
        )

        with pytest.raises(TenantNotBoundError):
            await service.get_wallet()
