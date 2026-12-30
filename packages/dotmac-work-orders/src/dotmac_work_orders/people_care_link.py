"""People with visits: a leaver's visits still ahead stand on "To hand over".
Nothing is reassigned by itself. Runs exactly when both run."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_zone
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_people import (
    AWAY_WORK,
    HANDOVER,
    NOT_BACK,
    AwayWork,
    HandoverSource,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_work_orders.field import give_back, hand_to
from dotmac_work_orders.lifecycle import TERMINAL_STATUSES
from dotmac_work_orders.models import WorkOrder

_GONE = LocalizedText("people.handover.gone", "This is not theirs any more")
_NOT = LocalizedText("people.handover.not_given", "It can't be given to them")


def _items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    rows = db.scalars(
        select(WorkOrder)
        .where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.installer_id == person,
            WorkOrder.status.not_in([s.value for s in TERMINAL_STATUSES]),
        )
        .order_by(WorkOrder.public_id)
    )
    return [(str(row.id), f"{row.public_id}: {row.title}") for row in rows]


def _in_days(
    db: Session, tenant_id: UUID, person: UUID, first: date, last: date
) -> int:
    """Visits of theirs planned inside those days, as the company counts days."""
    zone = company_zone(db, tenant_id)
    where = [
        WorkOrder.tenant_id == tenant_id,
        WorkOrder.installer_id == person,
        WorkOrder.status.not_in([s.value for s in TERMINAL_STATUSES]),
        WorkOrder.scheduled_start >= datetime.combine(first, time(), zone),
    ]
    if last < date.max - timedelta(days=1):
        after = datetime.combine(last + timedelta(days=1), time(), zone)
        where.append(WorkOrder.scheduled_start < after)
    return int(db.scalar(select(func.count()).select_from(WorkOrder).where(*where)))


def _held_by(ctx: ListContext, key: str, holder: UUID) -> WorkOrder:
    visit = ctx.db.get(WorkOrder, UUID(key), with_for_update=True)
    if (
        visit is None
        or visit.tenant_id != ctx.tenant_id
        or visit.installer_id != holder
        or visit.status in {s.value for s in TERMINAL_STATUSES}
    ):
        raise ActionRefused(_GONE)
    return visit


def _give(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    """By the planning's own road for another installer: material carried by
    the last one is kept from moving, and they are told of a planned visit."""
    visit = _held_by(ctx, key, holder)
    try:
        hand_to(visit, to)
    except DomainError as refused:
        raise ActionRefused(_NOT) from refused
    ctx.db.flush()


def _back(ctx: ListContext, key: str, holder: UUID) -> None:
    visit = _held_by(ctx, key, holder)
    try:
        give_back(visit)
    except DomainError as refused:
        raise ActionRefused(NOT_BACK) from refused
    ctx.db.flush()


module = ModuleManifest(
    code="people_work_orders",
    version="0.1.0a1",
    core=False,
    joins=("people", "work_orders"),
    job_package="dotmac_work_orders",
    effects=("none",),
    contributions=(
        Contribution(
            AWAY_WORK,
            AwayWork("visit", "Visits", "work_orders.visit.change", _in_days),
        ),
        Contribution(
            HANDOVER,
            HandoverSource(
                "visit", "Visit", "work_orders.visit.change", _items, _give, _back
            ),
        ),
    ),
)

__all__ = ["module"]
