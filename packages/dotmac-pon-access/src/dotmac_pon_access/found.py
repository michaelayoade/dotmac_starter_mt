"""ONTs an OLT sees and has not registered: kept as last read, and admitted
from the list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from dotmac_pon_access.contracts import AdmitOnt
from dotmac_pon_access.models import FoundOnt, Olt, Ont, PonPort
from dotmac_pon_access.service import PonAccessConflict, admit_ont
from dotmac_pon_access.visits import device_recorded


class FoundDevices:
    """For whatever reads OLTs: it reports what one sees."""

    def found(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        entries: Sequence[Mapping[str, Any]],
        now: datetime,
    ) -> None:
        """Replace what is held for the OLT of this device with ``entries``."""
        olt = db.scalar(
            select(Olt).where(
                Olt.tenant_id == tenant_id,
                or_(Olt.management_ref == device_ref, Olt.code == device_ref),
            )
        )
        if olt is None:
            return
        seen = {
            str(entry.get("serial", "")).strip().upper(): entry for entry in entries
        }
        seen.pop("", None)
        known = set(
            db.scalars(
                select(Ont.serial_number).where(
                    Ont.tenant_id == tenant_id,
                    Ont.serial_number.in_(list(seen)),
                    # a retired one seen again waits to be admitted again
                    Ont.retired_on.is_(None),
                )
            )
        )
        held = {
            row.serial_number: row
            for row in db.scalars(
                select(FoundOnt).where(FoundOnt.tenant_id == tenant_id)
            )
        }
        # what this OLT no longer reports is gone from the list
        gone = [
            row.id
            for serial, row in held.items()
            if row.olt_id == olt.id and row.state == "found" and serial not in seen
        ]
        if gone:
            db.execute(delete(FoundOnt).where(FoundOnt.id.in_(gone)))
        for serial, entry in seen.items():
            row = held.get(serial)
            if row is None:
                if serial in known:
                    continue
                row = FoundOnt(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    serial_number=serial[:160],
                    state="found",
                )
                db.add(row)
            row.olt_id = olt.id
            row.port = str(entry.get("port", ""))[:40]
            row.maker = str(entry.get("vendor_id") or "unknown")[:120]
            row.seen_at = now
            row.state = "admitted" if serial in known else "found"
        db.flush()


def admit_found(
    db: Session,
    *,
    tenant_id: UUID,
    found_id: UUID,
    pon_port_id: UUID,
    registration_ref: str,
    now: datetime,
) -> UUID:
    row = db.scalar(
        select(FoundOnt)
        .where(FoundOnt.tenant_id == tenant_id, FoundOnt.id == found_id)
        .with_for_update()
    )
    if row is None or row.state != "found":
        raise PonAccessConflict("this device is not waiting to be admitted")
    port = db.scalar(
        select(PonPort).where(PonPort.tenant_id == tenant_id, PonPort.id == pon_port_id)
    )
    if port is None or port.olt_id != row.olt_id:
        raise PonAccessConflict("that port is not on the OLT that sees it")
    made = admit_ont(
        db,
        tenant_id=tenant_id,
        command=AdmitOnt(
            serial_number=row.serial_number,
            vendor_family=row.maker,
            pon_port_id=pon_port_id,
            registration_ref=registration_ref,
            observed_at=now,
        ),
    )
    row.state = "admitted"
    db.flush()
    device_recorded(db, tenant_id, made.id)
    return made.id
