"""What a done visit says to whoever keeps customers' devices: the serial
numbers on its material lines, and which visit used a serial."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import VisitMaterial, WorkOrder


def _said(text: str | None) -> set[str]:
    # read as stock reads them; a number named twice is stock's to refuse
    return {
        part.strip()
        for part in (text or "").replace(",", "\n").splitlines()
        if part.strip()
    }


class _Visits:
    def serials(
        self, db: Session, tenant_id: UUID, visit_id: UUID
    ) -> tuple[str, set[str]] | None:
        visit = db.get(WorkOrder, visit_id)
        if visit is None or visit.tenant_id != tenant_id:
            return None
        lines = db.scalars(
            select(VisitMaterial).where(
                VisitMaterial.tenant_id == tenant_id,
                VisitMaterial.work_order_id == visit_id,
                VisitMaterial.quantity > 0,
            )
        )
        return visit.public_id, {one for x in lines for one in _said(x.serial_numbers)}

    def service_of(self, db: Session, tenant_id: UUID, visit_id: UUID) -> str | None:
        visit = db.get(WorkOrder, visit_id)
        if visit is None or visit.tenant_id != tenant_id:
            return None
        return visit.service_ref

    def old_one(
        self, db: Session, tenant_id: UUID, visit_id: UUID
    ) -> tuple[str, str] | None:
        """``(what was said of the old device, the service)`` of the visit."""
        visit = db.get(WorkOrder, visit_id)
        if visit is None or visit.tenant_id != tenant_id:
            return None
        if not visit.old_device or visit.service_id is None:
            return None
        if visit.moving and visit.old_device == "taken_along":
            return None  # it goes on working at the new address (D-810)
        return visit.old_device, str(visit.service_id)

    def visit_of(
        self, db: Session, tenant_id: UUID, serial_number: str
    ) -> tuple[UUID, str] | None:
        """The latest done visit with this serial on a material line."""
        wanted = serial_number.strip().upper()
        if not wanted:
            return None
        rows = db.execute(
            select(VisitMaterial.serial_numbers, WorkOrder.id, WorkOrder.public_id)
            .join(WorkOrder, WorkOrder.id == VisitMaterial.work_order_id)
            .where(
                VisitMaterial.tenant_id == tenant_id,
                VisitMaterial.quantity > 0,
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.status == Status.COMPLETED.value,
                func.upper(VisitMaterial.serial_numbers).contains(
                    wanted, autoescape=True
                ),
            )
            .order_by(WorkOrder.completed_at.desc())
        )
        for said, visit_id, number in rows:
            # a part of a longer number is another device
            if wanted in {one.upper() for one in _said(said)}:
                return visit_id, number
        return None


CONTRIBUTIONS = (Contribution("pon_access.visits", Partner("work_orders", _Visits())),)
