"""A sold order line drafts a visit, where the item is one that needs it.

Keyed by the line, so it is made once however often the event arrives. A line
that starts a project gets its visits from the project's steps instead.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import partner
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_work_orders.booking import customers_choose
from dotmac_work_orders.field import fill_place
from dotmac_work_orders.held import HELD_WHY, order_held
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import HELD, US, WAITING, keep
from dotmac_work_orders.records import asked_to_choose, told_held
from dotmac_work_orders.settings import SOLD_ITEMS_NEEDING_A_VISIT


def _made_for(db: Session, tenant_id: UUID, line_id: UUID) -> WorkOrder | None:
    return db.scalar(
        select(WorkOrder).where(
            WorkOrder.tenant_id == tenant_id, WorkOrder.order_line_id == line_id
        )
    )


def _was_offered(db: Session, visit: WorkOrder) -> bool:
    """Whether it stood offered when it was last held."""
    said = db.scalar(
        select(WorkOrderEvent.previous_status)
        .where(
            WorkOrderEvent.tenant_id == visit.tenant_id,
            WorkOrderEvent.work_order_id == visit.id,
            WorkOrderEvent.event == HELD,
        )
        .order_by(WorkOrderEvent.occurred_at.desc())
        .limit(1)
    )
    return said == Status.OFFERED.value


#: ``(db, tenant_id, customer_account_id) -> person or company``, or ``None``.
CUSTOMER_PERSON_POINT: Final = "work_orders.customer_person"


#: ``(db, tenant_id, order_id, order_line_id) -> person or company``, or ``None``.
SALE_PERSON_POINT: Final = "work_orders.sale_person"


def _person(db: Session, tenant_id: UUID, account: object) -> UUID | None:
    """The order names the customer's account, not the person."""
    asked = partner(CUSTOMER_PERSON_POINT)
    if not account or asked is None:
        return None
    return asked(db, tenant_id, UUID(str(account)))


def line_sold(event: Any, db: Session) -> None:
    tenant_id = event.tenant_id
    said = event.payload
    ref = str(said.get("catalogue_ref") or "").strip()
    line_id = UUID(str(said["line_id"]))
    listed = resolve(db, SOLD_ITEMS_NEEDING_A_VISIT, tenant_id=tenant_id) or ""
    wanted = {item.strip() for item in str(listed).split(",") if item.strip()}
    if ref not in wanted or _made_for(db, tenant_id, line_id) is not None:
        return
    customer = _person(db, tenant_id, said.get("customer_id"))
    record_id = uuid4()
    visit = WorkOrder(
        id=record_id,
        tenant_id=tenant_id,
        status=Status.DRAFT.value,
        priority="normal",
        public_id=f"V-{record_id.hex[:10].upper()}",
        title=str(said.get("description") or "Visit")[:200],
        customer_id=customer,
        order_line_id=line_id,
        order_id=UUID(str(said["order_id"])),
    )
    db.add(visit)
    db.flush()
    name_service(db, visit)
    fill_place(db, visit)
    db.flush()
    choosing = customer is not None and customers_choose(db, tenant_id)
    if order_held(db, tenant_id, line_id):
        # kept as if it stood offered, so that paying offers it
        was = Status.OFFERED.value if choosing else None
        keep(db.connection(), visit, HELD, by=US, now=datetime.now(UTC), was=was)
        visit.held_why = HELD_WHY
        db.flush()
    elif choosing:
        offer_time(db, visit)


def offer_time(db: Session, visit: WorkOrder, *, cause: str = "line_sold") -> None:
    """A sold visit is offered and its customer asked to choose a time."""
    # imported here: the manifest stands on this package
    from dotmac_work_orders.manifest import module

    with acting(db, module, WorkOrder, "offer", cause=cause):
        visit.status = Status.OFFERED.value
    keep(db.connection(), visit, WAITING, by=US, now=datetime.now(UTC))
    asked_to_choose(visit)


#: ``(db, tenant_id, order_line_id) -> reference``: the service, or the
#: subscription that has none yet, made from a sold line; empty while there is
#: none. Given by a link of whoever keeps services.
LINE_SERVICE_POINT: Final = "work_orders.line_services"


def name_service(db: Session, visit: WorkOrder) -> bool:
    """A visit drafted from a sold line installs what that line became. Asked
    when the visit is drafted, when it is done and by the job, so the order in
    which the two arrive does not matter. True once, when it is named."""
    line_id = visit.order_line_id or visit.sold_line_id
    if visit.service_ref or line_id is None:
        return False
    given = partner(LINE_SERVICE_POINT)
    if given is None:
        return False
    found = given(db, visit.tenant_id, line_id)
    if not found:
        return False
    visit.service_ref = found
    if visit.order_line_id is not None:
        # a project step's visit is no installation by itself: the step says so
        visit.work_type = visit.work_type or "installation"
    db.flush()
    return True


def _of_line(db: Session, tenant_id: UUID, line_id: UUID) -> list[WorkOrder]:
    """The visits drafted from a line, or asked by the project made for it."""
    return list(
        db.scalars(
            select(WorkOrder).where(
                WorkOrder.tenant_id == tenant_id,
                or_(
                    WorkOrder.order_line_id == line_id,
                    WorkOrder.sold_line_id == line_id,
                ),
            )
        )
    )


def line_cancelled(event: Any, db: Session) -> None:
    """One line was cancelled: its visits still in draft are let go. One that
    was planned in the meantime is marked, and a person decides."""
    # imported here: the manifest stands on this package
    from dotmac_work_orders.manifest import module

    for row in _of_line(db, event.tenant_id, UUID(str(event.payload["line_id"]))):
        db.refresh(row, with_for_update=True)
        row.order_cancelled_at = row.order_cancelled_at or datetime.now(UTC)
        if row.status in (Status.DRAFT.value, Status.OFFERED.value):
            # nobody pressed "Cancel": the sold line was cancelled
            with acting(db, module, WorkOrder, "cancel", cause="line_cancelled"):
                row.status = Status.CANCELED.value
    db.flush()


def order_cancelled(event: Any, db: Session) -> None:
    """Marks the visits the order's lines drafted; a person decides. Nothing is
    cancelled here."""
    rows = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == event.tenant_id,
            WorkOrder.order_id == UUID(str(event.payload["order_id"])),
            WorkOrder.order_cancelled_at.is_(None),
        )
    )
    for row in rows:
        row.order_cancelled_at = datetime.now(UTC)
    db.flush()


class SoldLines:
    """An entry of ``sales.line_work``."""

    def state(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        visit = _made_for(db, tenant_id, line_id)
        if visit is None:
            return ""
        return "done" if visit.status == Status.COMPLETED.value else "open"

    def started(self, db: Session, tenant_id: UUID, line_id: UUID) -> bool:
        """Once a visit is planned somebody has started; a draft has not."""
        untouched = (
            Status.DRAFT.value,
            Status.OFFERED.value,
            Status.CANCELED.value,
        )
        # one sent back to the planner is a draft with work begun
        return any(
            row.status not in untouched
            or (row.started_at is not None and row.status == Status.DRAFT.value)
            for row in _of_line(db, tenant_id, line_id)
        )

    def hold(self, db: Session, tenant_id: UUID, line_id: UUID) -> None:
        """The order waits for money again. A visit nobody has set out for goes
        back to draft, its time free; one begun or sent out is left alone. Safe
        to tell twice."""
        # imported here: the manifest stands on this package
        from dotmac_work_orders.manifest import module

        waiting = (
            Status.DRAFT.value,
            Status.OFFERED.value,
            Status.SCHEDULED.value,
        )
        for visit in _of_line(db, tenant_id, line_id):
            db.refresh(visit, with_for_update=True)
            if visit.held_why or visit.status not in waiting:
                continue
            keep(db.connection(), visit, HELD, by=US, now=datetime.now(UTC))
            visit.held_why = HELD_WHY
            planned = visit.scheduled_start
            if visit.status != Status.DRAFT.value:
                with acting(db, module, WorkOrder, "put_on_hold", cause="order_held"):
                    visit.status = Status.DRAFT.value
                    visit.scheduled_start = visit.scheduled_end = None
            # it stays; who plans is told that it waits
            told_held(visit, planned)
        db.flush()

    def release(self, db: Session, tenant_id: UUID, line_id: UUID) -> None:
        """Paid again. A visit the customer was asked to choose a time for is
        offered again, and so is the sale's own one nobody has asked yet, where
        customers choose; another is planned anew. Safe to tell twice."""
        for visit in _of_line(db, tenant_id, line_id):
            db.refresh(visit, with_for_update=True)
            if not visit.held_why:
                continue
            visit.held_why = None
            if visit.status != Status.DRAFT.value:
                continue
            if _was_offered(db, visit) or (
                visit.order_line_id is not None
                and visit.customer_id is not None
                and visit.scheduled_start is None
                and customers_choose(db, tenant_id)
            ):
                offer_time(db, visit, cause="order_paid")
        db.flush()

    def delivery(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> str:
        """A sold thing listed as needing a visit is delivered by the visit."""
        listed = resolve(db, SOLD_ITEMS_NEEDING_A_VISIT, tenant_id=tenant_id) or ""
        wanted = {item.strip() for item in str(listed).split(",") if item.strip()}
        return "delivers" if str(catalogue_ref or "").strip() in wanted else ""

    def bills_itself(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str
    ) -> bool:
        return False
