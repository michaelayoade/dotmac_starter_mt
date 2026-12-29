"""An item a person has put aside until a day.

It leaves their "Waiting for me" until then and stays counted. It is theirs
alone: it decides nothing, moves nothing and changes nobody's right.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_approvals.models import PutAside


def held(db: Session, tenant_id: UUID, person_id: UUID) -> dict[str, date]:
    """``{row id: day}`` of what is still aside today."""
    today = company_day(db, tenant_id, datetime.now(UTC))
    found = db.execute(
        select(PutAside.item, PutAside.until).where(
            PutAside.tenant_id == tenant_id,
            PutAside.person_id == person_id,
            PutAside.until > today,
        )
    )
    return dict(found.tuples().all())


def put(db: Session, tenant_id: UUID, person_id: UUID, item: str, until: date) -> None:
    bring_back(db, tenant_id, person_id, item)
    db.add(PutAside(tenant_id=tenant_id, person_id=person_id, item=item, until=until))
    db.flush()


def bring_back(db: Session, tenant_id: UUID, person_id: UUID, item: str) -> None:
    db.execute(
        delete(PutAside).where(
            PutAside.tenant_id == tenant_id,
            PutAside.person_id == person_id,
            PutAside.item == item,
        )
    )
    db.flush()
