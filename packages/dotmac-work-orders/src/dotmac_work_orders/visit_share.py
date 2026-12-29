"""The work orders as a list another application reads through the integrator:
the number, the sort, the status, the planned and the done day and the project.
No title (it often holds a name or an address, and there is no setting that
sends it), no customer, address, technician, note or money. A job keeps the
list up to date; a key with the right is the switch."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_work_orders.models import VisitShare, WorkOrder

RESOURCE: Final = "work_orders"
READ_SCOPE: Final = "work_orders.visit_share.read"
_DAYS: Final = ("planned_on", "done_on")
_FIELDS: Final = frozenset({"number", "kind", "status", "project", *_DAYS})
#: What the job may change on a row that is there.
_KEPT: Final = ("number", "sort", "status", "project", *_DAYS, "deleted_at")


def _said(row: Any) -> Mapping[str, Any]:
    days = {name: getattr(row, name) for name in _DAYS}
    return {
        "number": row.number,
        "kind": row.sort,
        "status": row.status,
        "project": None if row.project is None else str(row.project),
        **{name: day.isoformat() if day else None for name, day in days.items()},
    }


# The list another application reads. A job keeps it, and no page shows it.
existing(
    VisitShare,
    kind(
        "visit_share",
        "Work order told to another application",
        read=READ_SCOPE,
        change=READ_SCOPE,
        lifecycle=none("kept by a job from the visits"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("The other application is told what has gone."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("work_orders.visit_share",),
    ),
    number=text("Number", 80, uses=Use.LIST),
)

DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=VisitShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def refresh(db: Any, tenant_id: Any) -> int:
    """Bring the list up to the visits; how many there are."""
    zone = company_zone(db, tenant_id)
    visits = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == tenant_id, WorkOrder.active.is_(True)
        )
    ).all()
    held = {
        row.id: row
        for row in db.scalars(
            select(VisitShare).where(VisitShare.tenant_id == tenant_id)
        ).all()
    }
    # removed: told as gone, never just dropped
    kept_ids = {visit.id for visit in visits}
    for share_id, row in held.items():
        if share_id not in kept_ids and row.deleted_at is None:
            row.deleted_at = datetime.now(UTC)
    for visit in visits:
        planned, done = (
            at.astimezone(zone).date() if at else None
            for at in (visit.scheduled_start, visit.completed_at)
        )
        now = VisitShare(
            id=visit.id,
            tenant_id=tenant_id,
            number=visit.public_id,
            sort=None if visit.work_type is None else str(visit.work_type),
            status=str(visit.status),
            planned_on=planned,
            done_on=done,
            project=visit.project_id,
            deleted_at=None,  # one that was removed is brought back
        )
        was = held.get(visit.id)
        if was is None:
            db.add(now)
        # an unchanged row is not written, so the version stays
        elif any(getattr(was, n) != getattr(now, n) for n in _KEPT):
            db.merge(now)
    db.flush()
    return len(visits)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"work_orders": refresh(db, scope.tenant_id)})


__all__ = ["DECLARATION", "READ_SCOPE", "RESOURCE", "refresh", "router"]
