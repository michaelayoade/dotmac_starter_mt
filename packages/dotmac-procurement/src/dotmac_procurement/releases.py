"""A vendor asks for material for the work of an order; staff release it."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.commands import Locked
from dotmac_kernel.record_actions import Act, Step, actions_of
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_procurement.contracts import (
    Refused,
    VendorPersonStatus,
)
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    MaterialRelease,
    PurchaseOrder,
    PurchaseOrderLine,
    VendorPerson,
)


def _lines_project(db: Session, order: PurchaseOrder) -> str | None:
    """The one project an order's lines name, where the order names none."""
    named = db.execute(
        select(PurchaseOrderLine.project_id, PurchaseOrderLine.project_name)
        .where(
            PurchaseOrderLine.tenant_id == order.tenant_id,
            PurchaseOrderLine.order_id == order.id,
            PurchaseOrderLine.project_id.is_not(None),
        )
        .distinct()
    ).all()
    if not named:
        raise Refused("this order belongs to no project")
    if len(named) > 1:
        raise Refused("this order's lines are for several projects")
    return named[0].project_name


def ask_release(
    locked: Locked, order: PurchaseOrder, act: Act, now: datetime
) -> list[Any]:
    db: Session | None = object_session(order)
    assert db is not None
    person = signed_in_person(db)
    belongs = person is not None and db.scalar(
        select(VendorPerson.id).where(
            VendorPerson.tenant_id == order.tenant_id,
            VendorPerson.supplier_id == order.supplier_party_id,
            VendorPerson.person_id == person.id,
            VendorPerson.status == VendorPersonStatus.ACTIVE,
            VendorPerson.portal,
        )
    )
    if not belongs:
        raise Refused("a vendor's person asks for their own work")
    project = order.project_name
    if order.project_id is None:
        project = _lines_project(db, order)
    what = str(act.values.get("what") or "").strip()
    if not what:
        raise Refused("say what is needed")
    return [
        MaterialRelease(
            tenant_id=order.tenant_id,
            order_id=order.id,
            supplier_party_id=order.supplier_party_id,
            asked_by_id=UUID(str(person.id)),
            project_name=project,
            what=what,
        )
    ]


#: Where the reason of a refusal waits for the message about it, in this save.
REFUSED_WHY: Final = "procurement.refused_why"


def _refused(
    locked: Locked, row: MaterialRelease, act: Act, now: datetime
) -> list[Any]:
    db: Session | None = object_session(row)
    assert db is not None
    db.info.setdefault(REFUSED_WHY, {})[row.id] = act.reason
    return []


RELEASE_ACTIONS = actions_of(
    MaterialRelease, module=module, steps={"refuse": Step(rule=_refused)}
)


__all__ = ["RELEASE_ACTIONS", "ask_release"]
