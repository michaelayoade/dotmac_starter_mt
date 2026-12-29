"""The moments of a visit that can only be measured later if kept now: each day
agreed, and each change of it, with whether we or the customer asked; and the
waiting for the customer. Arrival, finished and checked are columns of the visit
(``arrived_at``, ``completed_at``, ``material_booked_at``).

Kept in ``work_order_events``. The first ``agreed`` row is the day first agreed:
a visit is on the promised day when it is finished on or before that day.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from dotmac_work_orders.models import WorkOrder, WorkOrderEvent

AGREED: Final = "agreed"
HELD: Final = "held"
WAITING: Final = "waiting"
ANSWERED: Final = "answered"
APPROVAL_TAKEN_BACK: Final = "approval_taken_back"
#: Finished work said not good; counted for the visit.
SENT_BACK: Final = "sent_back"
US: Final = "us"
CUSTOMER: Final = "customer"
#: Who asked for the day being set now; unsaid, it was us.
_BY: Final = "work_orders.asked_by"
_NOBODY: Final = UUID(int=0)


def asked_by(row: WorkOrder, who: str) -> None:
    """Said by the rule that sets the day, before it is saved."""
    session = sa.orm.object_session(row)
    if session is not None:
        session.info.setdefault(_BY, {})[row.id] = who


def keep(
    connection: Any,
    row: WorkOrder,
    what: str,
    *,
    by: str,
    now: datetime,
    was: str | None = None,
) -> None:
    start = row.scheduled_start
    said = {"by": by}
    if what == AGREED and start is not None:
        said["for"] = start.isoformat()
    connection.execute(
        sa.insert(WorkOrderEvent.__table__).values(
            id=uuid4(),
            tenant_id=row.tenant_id,
            work_order_id=row.id,
            actor_id=_NOBODY,
            event=what,
            previous_status=was or row.status,
            new_status=row.status,
            payload=said,
            occurred_at=now,
            received_at=now,
            client_event_id=uuid4(),
        )
    )


@event.listens_for(Session, "after_flush")
def _agreed_days(session: Session, context: object) -> None:
    """Whatever road sets or changes the day of a planned visit."""
    for row in (*session.new, *session.dirty):
        if not isinstance(row, WorkOrder):
            continue
        if (
            row.status in ("draft", "offered", "canceled")
            or row.scheduled_start is None
        ):
            continue
        state = inspect(row)
        status = state.attrs.status.history
        was = next(iter(status.deleted), None)
        if not (
            row in session.new
            or state.attrs.scheduled_start.history.has_changes()
            or was in ("draft", "offered")
        ):
            continue
        keep(
            session.connection(),
            row,
            AGREED,
            by=session.info.get(_BY, {}).pop(row.id, US),
            now=datetime.now(UTC),
            was=was,
        )


__all__ = [
    "AGREED",
    "ANSWERED",
    "APPROVAL_TAKEN_BACK",
    "CUSTOMER",
    "US",
    "WAITING",
    "asked_by",
    "keep",
]
