"""Tenant -> console partner id, via the auth store (tenant slug == partner id, spec 0083)."""

from __future__ import annotations

import re
from typing import Any

PARTNER_ID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class AuthStorePartnerResolver:
    """Only tenants whose slug is a console partner UUID count as partner tenants (anything else is unbillable)."""

    def __init__(self, auth_store: Any) -> None:
        self._store = auth_store

    async def partner_for_tenant(self, tenant_id: str) -> str | None:
        """The tenant's partner id, or None for system/manual tenants."""
        tenant = await self._store.get_tenant(tenant_id)
        slug = getattr(tenant, "slug", "") if tenant is not None else ""
        return slug if PARTNER_ID_PATTERN.match(slug) else None
