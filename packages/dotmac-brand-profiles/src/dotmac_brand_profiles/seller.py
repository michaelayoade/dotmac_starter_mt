"""The company as it prints on an invoice, handed to whoever makes one."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy.orm import Session

from dotmac_brand_profiles.pages import TENANT_LEVEL, address_text
from dotmac_brand_profiles.service import _active_versions_at, legal_values


class _Seller:
    def details(self, db: Session, tenant_id: UUID) -> dict[str, object] | None:
        """Legal name, address lines, tax number and contact; None until both
        of the first two are set on the Organisation page."""
        held = legal_values(db, tenant_id=tenant_id, scope_type=TENANT_LEVEL)
        if held is None:
            return None
        lines = address_text(held.legal_address).splitlines()
        if not lines:
            return None
        return {
            "name": held.legal_name,
            "lines": lines,
            "tax_number": held.tax_number,
            "email": _contact(db, tenant_id, "support_email"),
            "phone": _contact(db, tenant_id, "support_phone"),
        }


def _contact(db: Session, tenant_id: UUID, name: str) -> str:
    for version in _active_versions_at(db, tenant_id, TENANT_LEVEL, None, None):
        if said := (getattr(version, name, None) or "").strip():
            return said
    return ""


PARTNER: Final = Partner("company", _Seller())

__all__ = ["PARTNER"]
