"""Where sites of given kinds stand, for whoever asks how near the network is."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_inventory.models import Site


def standing(
    db: Session, tenant_id: UUID, kinds: Sequence[str]
) -> list[tuple[float, float]]:
    found = []
    for said in db.scalars(
        select(Site.position).where(
            Site.tenant_id == tenant_id,
            Site.retired_on.is_(None),
            Site.position.is_not(None),
            func.lower(Site.site_kind).in_(list(kinds)),
        )
    ):
        latitude, longitude = str(said).split(",")
        found.append((float(latitude), float(longitude)))
    return found
