"""Where a link to accept a quote may send its code: an address the person
confirmed themselves."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.access_links import HeldAddress
from dotmac_party.addresses import confirmed_addresses
from dotmac_sales import accept_link
from sqlalchemy.orm import Session


def _address(db: Session, tenant_id: UUID, party_id: UUID) -> HeldAddress | None:
    held = confirmed_addresses(db, tenant_id, party_id)
    return HeldAddress(*held[0]) if held else None


def install() -> None:
    accept_link.ADDRESS[:] = [_address]


__all__ = ["install"]
