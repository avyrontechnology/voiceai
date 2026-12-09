"""Wallet business logic service."""

from __future__ import annotations

from typing import Any

from voiceai.common.logger import get_logger
from voiceai.common.tenancy import current_tenant
from voiceai.modules.wallet.adapters.console_grpc import WalletServiceClient
from voiceai.modules.wallet.constants import DEFAULT_LEDGER_LIMIT, IMPORT_LOG, TOPUP_LOG
from voiceai.modules.wallet.exceptions import ensure_template_found
from voiceai.modules.wallet.helpers import import_payload
from voiceai.modules.wallet.models import LedgerEntry, StoredTemplate, Wallet
from voiceai.modules.wallet.repository import WalletRepository
from voiceai.modules.wallet.schemas import WalletContract
from voiceai.modules.wallet.static_methods import render_template, summarize_template
from voiceai.modules.wallet.utils import new_ledger_entry

TopUpRequest = WalletContract.TopUpRequest
Template = WalletContract.Template
TemplateSummary = WalletContract.TemplateSummary

logger = get_logger("wallet")


class WalletService:
    """Service layer for wallet and templates.

    Balance reads only (Phase 5 of the console-core auth/RBAC/wallet
    migration — see ``.claude/plans/merry-dancing-giraffe.md``) can be
    delegated to console-core's WalletRPCService instead of the local
    singleton row, when ``console_wallet_client`` is given. Top-up and
    ledger stay local unconditionally — console-core exposes no RPC for
    either, only ``GetWalletsByPartnerIds`` and ``WalletDebit``. This is a
    deliberate split, not an oversight: once the console path is active,
    the balance ``get_wallet`` reports comes from console-core and
    ``topup_wallet`` can no longer move it — a future phase needs its own
    console-core RPCs before top-up/ledger can cut over too.

    The console path is call-time, not construction-time: it reads the
    ambient ``current_tenant().tenant_id`` (bound per request by
    ``ConsoleAuthMiddleware``), which is only a real console-core
    partner_id when ``CONSOLE_AUTH_ENABLED`` is also on — the container is
    what ties those two flags together, by only ever constructing this
    service with a non-``None`` client in that case.
    """

    def __init__(self, repository: WalletRepository, console_wallet_client: WalletServiceClient | None = None) -> None:
        self._repository = repository
        self._console_wallet_client = console_wallet_client

    async def get_wallet(self) -> Wallet:
        """Get the current balance — console-core's if wired, else the local singleton."""
        if self._console_wallet_client is not None:
            return await self._get_console_wallet()
        return await self._repository.get_wallet()

    async def _get_console_wallet(self) -> Wallet:
        """Look up the ambient tenant's balance via console-core.

        Raises:
            TenantNotBoundError: No request bound a tenant — a wiring bug,
                same as every other ambient-tenant read in this codebase.
        """
        tenant_id = current_tenant().tenant_id
        wallets = await self._console_wallet_client.get_wallets_by_partner_ids([tenant_id])
        if not wallets:
            # Fail open to a zero balance, not an error: an unprovisioned
            # partner wallet is a legitimate state (mirrors the local
            # repository materializing a zero-balance row on first read),
            # not a transport failure to surface as one.
            return Wallet(currency="")
        wallet = wallets[0]
        return Wallet(id=wallet.get("id"), balance_credits=wallet["balance"], currency=wallet["currency"])

    async def topup_wallet(self, payload: TopUpRequest) -> Wallet:
        """Add credits to the wallet and record a ledger entry."""
        wallet = await self._repository.get_wallet()
        wallet.balance_credits += payload.amount_credits
        wallet.touch()
        await self._repository.save_wallet(wallet)

        entry = new_ledger_entry("topup", payload.amount_credits, payload.reason)
        await self._repository.add_ledger_entry(entry)
        logger.info(TOPUP_LOG, payload.amount_credits, entry.id)
        return wallet

    async def list_ledger(self, limit: int = DEFAULT_LEDGER_LIMIT, entry_type: str | None = None) -> list[LedgerEntry]:
        """List the newest `limit` ledger entries, newest first, optionally of one type."""
        return await self._repository.list_ledger(limit=limit, entry_type=entry_type)

    @staticmethod
    def _summarize(stored: StoredTemplate) -> TemplateSummary:
        """Project a stored row into the list-safe summary shape (delegates to static_methods)."""
        return summarize_template(stored)

    async def list_templates(self) -> list[TemplateSummary]:
        """List summary of all stored seed templates."""
        return [summarize_template(stored) for stored in await self._repository.list_templates()]

    async def get_template(self, template_id: str) -> Template:
        """Get full template by ID."""
        stored = ensure_template_found(await self._repository.get_template(template_id), template_id)
        return render_template(stored)

    async def import_template(self, template_id: str) -> dict[str, Any]:  # why: agent payloads are free-form JSON
        """Import a template (returns agent payload)."""
        template = await self.get_template(template_id)
        logger.info(IMPORT_LOG, template_id)
        return import_payload(template.agent_payload)
