"""The serial of a device used on a visit goes along to its customer device
record, so the visit shows the device and the record says which visit.

Nothing is handed out, assigned or sent to a device by this: that stays a
person's action.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_pon_access import service
from dotmac_pon_access.models import Ont

#: One partner says ``serials(db, tenant_id, visit_id)``, the visit's number and
#: the serial numbers on its material lines, and ``visit_of(db, tenant_id,
#: serial)``, the done visit that used one. None where there is no such visit.
POINT: Final = "pon_access.visits"


def _visits() -> list[Any]:
    return [x.target for x in active_contributions(POINT)]  # type: ignore[attr-defined]


def visit_service(db: Session, tenant_id: UUID, visit_id: UUID) -> str | None:
    """The service a visit was for, where whoever keeps visits says one."""
    for visits in _visits():
        said = getattr(visits, "service_of", None)
        found = None if said is None else said(db, tenant_id, visit_id)
        if found:
            return str(found)
    return None


def _link(
    db: Session, tenant_id: UUID, device_id: UUID, visit_id: UUID, number: str
) -> None:
    service.revise(
        db,
        tenant_id=tenant_id,
        model=Ont,
        record_id=device_id,
        changes={"visit_id": visit_id, "visit_name": number[:200]},
    )


def _old_one(db: Session, tenant_id: UUID, visit_id: UUID, new: set[str]) -> None:
    """What the visit said of the old device goes onto it. Where it could be
    more than one device, none is guessed."""
    for visits in _visits():
        said = getattr(visits, "old_one", None)
        found = None if said is None else said(db, tenant_id, visit_id)
        if found is None:
            continue
        what, service_ref = found
        rows = [
            row
            for row in db.scalars(
                select(Ont).where(
                    Ont.tenant_id == tenant_id,
                    or_(
                        Ont.service_subject_ref == service_ref,
                        (Ont.due_back_from == service_ref)
                        & Ont.due_back_since.is_not(None),
                    ),
                )
            )
            if row.serial_number.upper() not in new
        ]
        if len(rows) > 1:
            rows = [row for row in rows if row.due_back_since is not None]
        if len(rows) == 1:
            service.old_device_said(db, rows[0], what, service_ref, datetime.now(UTC))


def visit_done(event: Any, db: Session) -> None:
    visit_id = UUID(str(event.payload["visit_id"]))
    used: set[str] = set()
    for visits in _visits():
        found = visits.serials(db, event.tenant_id, visit_id)
        if found is None:
            continue
        number, serials = found
        wanted = {serial.upper() for serial in serials}
        used |= wanted
        if not wanted:
            continue
        for device_id in db.scalars(
            select(Ont.id).where(
                Ont.tenant_id == event.tenant_id,
                func.upper(Ont.serial_number).in_(wanted),
                Ont.visit_id.is_(None),
            )
        ).all():
            _link(db, event.tenant_id, device_id, visit_id, number)
    _old_one(db, event.tenant_id, visit_id, used)


def device_recorded(db: Session, tenant_id: UUID, device_id: UUID) -> None:
    """A device recorded after its visit was done; a visit already named stays."""
    serial = db.scalar(
        select(Ont.serial_number).where(
            Ont.tenant_id == tenant_id, Ont.id == device_id, Ont.visit_id.is_(None)
        )
    )
    if serial is None:
        return
    for visits in _visits():
        if found := visits.visit_of(db, tenant_id, serial):
            _link(db, tenant_id, device_id, *found)
            return


__all__ = ["POINT", "device_recorded", "visit_done"]
