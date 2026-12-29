"""Visits not finished, before a customer is closed
(``customers.still_stands``). Which visits are an account's is said by the
application: a visit holds a person and a service, not an account."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Final
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import CLOSE_OPEN_VISITS

#: ``(db, tenant_id, account_id) -> (the account's people, its services)``.
VisitsOf = Callable[[Session, UUID, UUID], tuple[Sequence[UUID], Sequence[UUID]]]

_OF: list[VisitsOf] = []
_DONE = (Status.COMPLETED.value, Status.APPROVED.value, Status.CANCELED.value)


def bind_visits_of(port: VisitsOf | None) -> None:
    _OF[:] = [] if port is None else [port]


class _OpenVisits:
    label = "Visits not finished"
    right = "work_orders.visit.read"
    level = CLOSE_OPEN_VISITS

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        if not _OF:
            raise RuntimeError("work orders: nothing says an account's visits")
        people, services = _OF[0](db, tenant_id, account_id)
        found = select(WorkOrder.id).where(
            WorkOrder.tenant_id == tenant_id,
            or_(
                WorkOrder.service_id.in_(services),
                and_(
                    WorkOrder.service_id.is_(None),
                    WorkOrder.customer_id.in_(people),
                ),
            ),
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        if not _OF:
            # a close must not pass because nobody said whose visits these are
            raise RuntimeError("work orders: nothing says an account's visits")
        people, services = _OF[0](db, tenant_id, account_id)
        rows = db.scalars(
            select(WorkOrder)
            .where(
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.status.not_in(_DONE),
                or_(
                    WorkOrder.service_id.in_(services),
                    # a person may hold several accounts: only visits of none
                    and_(
                        WorkOrder.service_id.is_(None),
                        WorkOrder.customer_id.in_(people),
                    ),
                ),
            )
            .order_by(WorkOrder.public_id)
        )
        return [
            (f"Visit {row.public_id}: {row.title}", "visit", str(row.id))
            for row in rows
        ]


OPEN_VISITS: Final = _OpenVisits()

__all__ = ["OPEN_VISITS", "VisitsOf", "bind_visits_of"]
