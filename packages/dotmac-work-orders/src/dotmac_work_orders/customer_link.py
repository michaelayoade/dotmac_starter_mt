"""A sold line names a customer account; a visit names the person or company
behind it. Runs exactly while both modules run.

What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from dotmac_customers import party_of
from dotmac_customers.timeline import TIMELINE_POINT, Account, Moment, Source
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.sold import CUSTOMER_PERSON_POINT


def _visits(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    """A visit names the person or company, not the account."""
    if a.party_id is None:
        return ()
    when = func.coalesce(
        WorkOrder.completed_at, WorkOrder.scheduled_start, WorkOrder.created_at
    )
    rows = db.execute(
        select(WorkOrder.id, when, WorkOrder.title, WorkOrder.status)
        .where(WorkOrder.tenant_id == a.tenant_id, WorkOrder.customer_id == a.party_id)
        .order_by(when.desc(), WorkOrder.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(str(key), at, title, str(status).replace("_", " "))
        for key, at, title, status in rows
    )


VISITS: Final = Source("work_orders.visits", "visit", "Visit", _visits)


def person_of(db: Session, tenant_id: UUID, account_id: UUID) -> UUID | None:
    return party_of(db, tenant_id, account_id)


module = ModuleManifest(
    code="work_orders_customers",
    version="0.1.0",
    joins=("work_orders", "customers"),
    effects=("none",),
    contributions=(
        Contribution(
            CUSTOMER_PERSON_POINT, Partner("work_orders_customers", person_of)
        ),
        Contribution(TIMELINE_POINT, Partner("work_orders.visits", VISITS)),
    ),
)

__all__ = ["module", "person_of"]
