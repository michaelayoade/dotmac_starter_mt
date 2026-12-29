"""A device's custody history: one line where it moves, never at a poll."""

from __future__ import annotations

from datetime import datetime
from typing import Final

from dotmac_kernel.audit_record import person_asking, running_job, service_acting
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control.models import Custody, DeviceAccess, DeviceCustodyEvent

#: Why a device moved, as the sentence the history shows. A reason a person
#: typed is kept as typed.
_WHY: Final = {
    "taken off a service": "Taken off a service",
    "given back to the same service": "Given back to the same service",
    "received back": "Received back",
    "cleared": "Cleared, with nothing left waiting for it",
    "reset by hand and checked": "Reset by hand and checked",
    "not_withdrawn": "A change sent to it couldn't be taken back",
    "reset_failed": "The reset didn't succeed",
    "not_confirmed": "The reset couldn't be confirmed",
    "task_still_waiting": "A change is still waiting on the management server",
    "reset_by_hand": "It has to be reset by hand",
    "reset_not_sent": "The reset wasn't sent",
}


def _by(db: Session) -> str:
    job = running_job()
    said = person_asking(db) or service_acting(db)
    return str(said or (f"job: {job}" if job else "the system"))[:200]


def _last_whose(db: Session, access: DeviceAccess) -> str | None:
    return db.scalar(
        select(DeviceCustodyEvent.whose)
        .where(
            DeviceCustodyEvent.tenant_id == access.tenant_id,
            DeviceCustodyEvent.access_id == access.id,
            DeviceCustodyEvent.whose.is_not(None),
        )
        .order_by(DeviceCustodyEvent.at.desc())
        .limit(1)
    )


def moved(
    db: Session,
    access: DeviceAccess,
    was: Custody,
    became: Custody,
    *,
    at: datetime,
    why: str | None = None,
    whose: str | None = None,
    by: str | None = None,
) -> DeviceCustodyEvent:
    """The line of this move, added to the session and returned. ``whose`` not
    said: whoever it was last taken from or given to."""
    row = DeviceCustodyEvent(
        tenant_id=access.tenant_id,
        access_id=access.id,
        device_ref=access.device_ref,
        was=was.value,
        became=became.value,
        at=at,
        by_ref=(by or _by(db))[:200],
        why=_WHY.get(why or "", why or "")[:240] or None,
        whose=whose or access.held_for or _last_whose(db, access),
    )
    db.add(row)
    return row
