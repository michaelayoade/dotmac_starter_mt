"""Surveys with Party: the address a person's contacts give."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_party import contact_addresses
from sqlalchemy.orm import Session

from dotmac_surveys.sending import ADDRESSES


def contact_address(db: Session, tenant_id: UUID, party_id: UUID) -> str | None:
    # an invitation is no offer
    found = contact_addresses(db, tenant_id, [party_id], "email", offers=False)
    return dict(found).get(party_id)


module = ModuleManifest(
    code="surveys_party",
    version="0.1.0",
    joins=("surveys", "party"),
    effects=("none",),
    contributions=(Contribution(ADDRESSES, Partner("surveys_party", contact_address)),),
)

__all__ = ["contact_address", "module"]
