"""Whose contract it is, and where a link to sign it may send its code. Runs
exactly when commercial agreements, customers and party run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import party_of
from dotmac_kernel.access_links import HeldAddress
from dotmac_kernel.modules import ModuleManifest
from dotmac_party.addresses import confirmed_addresses
from sqlalchemy.orm import Session

from dotmac_commercial_agreements import ports


def _sign_address(
    db: Session, tenant_id: UUID, customer_id: UUID
) -> HeldAddress | None:
    """Only an address the customer confirmed themselves, the oldest first."""
    party_id = party_of(db, tenant_id, customer_id)
    if party_id is None:
        return None
    held = confirmed_addresses(db, tenant_id, party_id)
    return HeldAddress(*held[0]) if held else None


ports.CUSTOMER_PARTY[:] = [party_of]
ports.SIGN_ADDRESS[:] = [_sign_address]

module = ModuleManifest(
    code="commercial_agreements_customers",
    version="0.1.0",
    joins=("commercial_agreements", "customers", "party"),
    effects=("none",),
)

__all__ = ["module"]
