"""The cable end something is plugged into: by id, so that both ends are
known to be there."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant.models import Structure, Termination


class FibreEnds:
    def named(self, db: Session, tenant_id: UUID, ref: str) -> bool:
        """Whether an end at a standing point is called so."""
        found = db.scalar(
            select(Termination.id)
            .join(Structure, Structure.id == Termination.structure_id)
            .where(
                Termination.tenant_id == tenant_id,
                Termination.endpoint_ref == ref,
                Structure.retired_on.is_(None),
            )
            .limit(1)
        )
        return found is not None

    def end_of(self, db: Session, tenant_id: UUID, end_id: UUID) -> str | None:
        """What the end is called, or None where there is no such end or its
        point is retired."""
        return db.scalar(
            select(Termination.endpoint_ref)
            .join(Structure, Structure.id == Termination.structure_id)
            .where(
                Termination.tenant_id == tenant_id,
                Termination.id == end_id,
                Structure.retired_on.is_(None),
            )
        )
