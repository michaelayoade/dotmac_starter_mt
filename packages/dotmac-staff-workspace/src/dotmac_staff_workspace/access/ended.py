"""Whether somebody's employment has ended, where the employment records are
kept. Said on the Users list beside their roles; it refuses nothing."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.employment import employment_road
from sqlalchemy import select
from sqlalchemy.orm import Session


def ended_among(db: Session, tenant_id: UUID, people: Sequence[UUID]) -> set[UUID]:
    """Of these, whose employment has ended."""
    road = employment_road()
    if road is None or road.left is None or not people:
        return set()
    day = company_day(db, tenant_id, datetime.now(UTC))
    gone = road.left(db, tenant_id, day).subquery()
    column = next(iter(gone.c))
    return set(db.scalars(select(column).where(column.in_(list(people)))))


def employment_ended(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    return bool(ended_among(db, tenant_id, [party_id]))


__all__ = ["employment_ended", "ended_among"]
