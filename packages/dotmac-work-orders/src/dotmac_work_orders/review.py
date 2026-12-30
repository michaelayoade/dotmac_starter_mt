"""A finished visit looked at point by point, and the follow-up visit."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.commands import Locked
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.record_actions import Act
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import and_, false, func, select
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.definitions import PointResult, ReviewPoint, VisitReview
from dotmac_work_orders.lifecycle import TERMINAL_STATUSES, Status
from dotmac_work_orders.models import VisitMaterial, WorkOrder
from dotmac_work_orders.settings import (
    OTHERS_APPROVE_MATERIAL,
    REVIEW_BEFORE_APPROVAL,
)

_PASSED = (PointResult.MET.value, PointResult.NOT_APPLICABLE.value)
#: What a follow-up takes over. Not the person, the money, the sold line, the
#: project step (the first visit finished it) or what was found on the day.
_TAKEN_OVER = (
    "title",
    "priority",
    "work_type",
    "customer_id",
    "project_id",
    "project_name",
    "ticket_id",
    "ticket_title",
    "service_id",
    "service_title",
    "service_ref",
    "address",
    "access_notes",
    "contact_name",
    "contact_phone",
    "skills",
    "estimated_duration_minutes",
)


def _held(row: WorkOrder) -> Session:
    db = object_session(row)
    assert db is not None
    return db


def _points(db: Session, row: WorkOrder) -> list[ReviewPoint]:
    return list(
        db.scalars(
            select(ReviewPoint)
            .where(ReviewPoint.tenant_id == row.tenant_id, ReviewPoint.active.is_(True))
            .order_by(ReviewPoint.name, ReviewPoint.id)
        )
    )


def _lines(db: Session, row: WorkOrder) -> list[VisitReview]:
    return list(
        db.scalars(
            select(VisitReview).where(
                VisitReview.tenant_id == row.tenant_id,
                VisitReview.work_order_id == row.id,
            )
        )
    )


def review(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    """A line for each point in use that the visit has none for; what was said
    already stays."""
    db = _held(row)
    points = _points(db, row)
    if not points:
        raise BadRequestError("Write the points to review first.")
    have = {line.point_id for line in _lines(db, row)}
    last = db.scalar(
        select(func.max(VisitReview.line)).where(
            VisitReview.tenant_id == row.tenant_id,
            VisitReview.work_order_id == row.id,
        )
    )
    number = last or 0
    for point in points:
        if point.id in have:
            continue
        number += 1
        db.add(
            VisitReview(
                id=uuid4(),
                tenant_id=row.tenant_id,
                work_order_id=row.id,
                line=number,
                point_id=point.id,
                result=PointResult.NOT_REVIEWED.value,
            )
        )
    db.flush()
    return []


def not_reviewed(locked: Locked, row: WorkOrder) -> str | None:
    """Why the visit can't be approved yet, where the company asks for the
    review first."""
    db = _held(row)
    spec = REVIEW_BEFORE_APPROVAL
    if not resolve_value(db, spec.domain, spec.key, tenant_id=row.tenant_id):
        return None
    said = {line.point_id: line.result for line in _lines(db, row)}
    if any(said.get(point.id) not in _PASSED for point in _points(db, row)):
        return "Review every point first: each is met or does not apply."
    return None


def _used() -> Any:
    """That the visit has material that approving would take out of stock."""
    return (
        select(VisitMaterial.id)
        .where(
            VisitMaterial.tenant_id == WorkOrder.tenant_id,
            VisitMaterial.work_order_id == WorkOrder.id,
            VisitMaterial.quantity > 0,
        )
        .exists()
    )


def own_material(db: Any, tenant_id: Any, person_id: Any) -> Any:
    """The visits somebody else has to approve, where the company says so."""
    spec = OTHERS_APPROVE_MATERIAL
    if not resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id):
        return false()
    return and_(WorkOrder.installer_id == person_id, _used())


def not_own_material(locked: Locked, row: WorkOrder) -> str | None:
    """Where the company says so, whoever did the visit doesn't approve what
    they used."""
    mine = _held(row).scalar(
        select(WorkOrder.id).where(
            WorkOrder.tenant_id == row.tenant_id,
            WorkOrder.id == row.id,
            own_material(_held(row), row.tenant_id, UUID(locked.actor_id)),
        )
    )
    if mine is None:
        return None
    return "You did this visit: somebody else approves it."


def open_follow_up(locked: Locked, row: WorkOrder) -> str | None:
    waiting = _held(row).scalar(
        select(WorkOrder.public_id)
        .where(
            WorkOrder.tenant_id == row.tenant_id,
            WorkOrder.follows_id == row.id,
            WorkOrder.status.not_in([status.value for status in TERMINAL_STATUSES]),
        )
        .limit(1)
    )
    return None if waiting is None else f"Visit {waiting} already follows this one."


def follow_up(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    """A new draft visit for what is left, tied to this one; nobody is chosen."""
    db = _held(row)
    record_id = uuid4()
    db.add(
        WorkOrder(
            id=record_id,
            tenant_id=row.tenant_id,
            status=Status.DRAFT.value,
            public_id=f"V-{record_id.hex[:10].upper()}",
            follows_id=row.id,
            description=value.values["left_to_do"],
            **{name: getattr(row, name) for name in _TAKEN_OVER},
        )
    )
    db.flush()
    return []
