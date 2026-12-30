"""Where a device stands, for words a customer may read."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_network_inventory.models import Node, Site


def place_of(db: Session, tenant_id: UUID, device_ref: str) -> str:
    """ "<kind of equipment> at <site>", or "" where the records don't say."""
    found = db.execute(
        select(Node.kind, Site.name)
        .join(Site, Site.id == Node.site_id)
        .where(
            Node.tenant_id == tenant_id,
            Site.tenant_id == tenant_id,
            or_(Node.management_identity == device_ref, Node.code == device_ref),
        )
        .limit(1)
    ).first()
    return "" if found is None else f"{found[0].upper()} fault at {found[1]}"


def names_of(db: Session, tenant_id: UUID, refs: Sequence[str]) -> list[str]:
    """Every name of every device of the organisation, not only of those in
    ``refs``: words for customers name none of them. A device called after its
    place is not counted: the place may be said."""
    found = db.execute(
        select(Node.name, Node.code, Node.management_identity).where(
            Node.tenant_id == tenant_id
        )
    )
    places = {
        str(name).strip().casefold()
        for name in db.scalars(select(Site.name).where(Site.tenant_id == tenant_id))
    }
    return [
        name
        for row in found
        for name in row
        if name and name.strip().casefold() not in places
    ]
