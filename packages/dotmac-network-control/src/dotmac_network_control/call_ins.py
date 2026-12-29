"""A customer device that calls the management server for the first time.

One whose serial is a recorded customer device is taken in: the record learns
its id there, and nothing is sent. Any other is only listed. Serials are
compared as written, capitals aside; nothing is guessed from a part of one.
A serial that two calls say is taken in by nobody.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_control import desired, kinds, settings, tasks
from dotmac_network_control.models import AcsCallIn, Custody, DeviceAccess

_READ: Final = "acs.device.registered.v1"
#: How far back the first read of a management server goes.
_FIRST_LOOK: Final = timedelta(days=30)


def take_in(db: Session, tenant_id: UUID, call_id: UUID) -> bool:
    """A person says the waiting one is the recorded device."""
    row = db.scalar(
        select(AcsCallIn)
        .where(AcsCallIn.tenant_id == tenant_id, AcsCallIn.id == call_id)
        .with_for_update()
    )
    if row is None or row.state != "waiting":
        return False
    _match(db, tenant_id, row, joined=True)
    db.flush()
    return row.state == "taken_in"


def records_of(db: Session, tenant_id: UUID, serial: str) -> list[DeviceAccess]:
    """The device records of the serial a device states."""
    return list(
        db.scalars(
            select(DeviceAccess).where(
                DeviceAccess.tenant_id == tenant_id,
                func.upper(func.trim(DeviceAccess.device_ref))
                == normalize_serial(serial),
            )
        )
    )


def said_twice(db: Session, tenant_id: UUID, row: AcsCallIn) -> bool:
    """Another call states the same serial: neither proves which it is."""
    return (
        db.scalar(
            select(AcsCallIn.id)
            .where(
                AcsCallIn.tenant_id == tenant_id,
                AcsCallIn.id != row.id,
                func.upper(func.trim(AcsCallIn.serial_number))
                == normalize_serial(row.serial_number),
            )
            .limit(1)
        )
        is not None
    )


def _match(db: Session, tenant_id: UUID, row: AcsCallIn, *, joined: bool) -> None:
    """What the records say of the serial the device states. ``joined``: it may
    be taken in now; a serial alone proves nothing."""
    held = records_of(db, tenant_id, row.serial_number)
    access = held[0] if len(held) == 1 else None
    if not held:
        row.state = "unknown"
    elif access is None:
        row.state = "sort_out"  # two records of one serial: a person sorts it
    elif access.remote_ref == row.remote_ref and access.connection == row.connection:
        row.state = "taken_in"
    elif said_twice(db, tenant_id, row):
        row.state = "sort_out"
    elif not (kinds.of(access.device_type).vacant and access.custody is Custody.OK):
        row.state = "sort_out"
    elif not joined:
        row.state = "waiting"
    else:
        desired.attach(
            db,
            tenant_id=tenant_id,
            device_ref=access.device_ref,
            device_type="acs",
            connection=row.connection,
            remote_ref=row.remote_ref,
        )
        row.state = "taken_in"


def keep(
    db: Session,
    tenant_id: UUID,
    connection: str,
    devices: list[Mapping[str, Any]],
) -> int:
    """List each new call, then try again every one not taken in."""
    held = set(
        db.scalars(
            select(AcsCallIn.remote_ref).where(
                AcsCallIn.tenant_id == tenant_id,
                AcsCallIn.connection == connection,
            )
        )
    )
    new = 0
    for said in devices:
        ref, serial = str(said.get("device") or ""), said.get("serial_number")
        try:
            when = datetime.fromisoformat(str(said.get("registered")))
        except ValueError:
            continue
        if not ref or not serial or ref in held:
            continue
        held.add(ref)
        new += 1
        db.add(
            AcsCallIn(
                tenant_id=tenant_id,
                connection=connection,
                remote_ref=ref[:256],
                serial_number=str(serial)[:128],
                maker=str(said.get("manufacturer") or "")[:128] or None,
                device_model=str(said.get("product_class") or "")[:128] or None,
                registered_at=when if when.tzinfo else when.replace(tzinfo=UTC),
                state="unknown",
            )
        )
    db.flush()
    spec = settings.CALL_IN_SERVER_CLOSED
    closed = bool(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id))
    for row in db.scalars(
        select(AcsCallIn).where(
            AcsCallIn.tenant_id == tenant_id,
            AcsCallIn.connection == connection,
            AcsCallIn.state != "taken_in",
        )
    ):
        _match(db, tenant_id, row, joined=closed)
    db.flush()
    return new


def read_call_ins(sessions: Any, scope: object, context: Any) -> JobOutcome:
    carrier = tasks.carrier()
    if carrier is None:
        return JobOutcome(detail="no way to the devices is installed", counters={})
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        if outside_paused(db):  # held, and nothing counted (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    with sessions.transaction() as db:
        spec = settings.CALL_IN_CONNECTION
        connection = str(
            resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id) or ""
        ).strip()
        if not connection:
            return JobOutcome(detail="off", counters={})
        since = db.scalar(
            select(func.max(AcsCallIn.registered_at)).where(
                AcsCallIn.tenant_id == tenant_id,
                AcsCallIn.connection == connection,
            )
        )
    since = since or datetime.now(UTC) - _FIRST_LOOK
    since = since if since.tzinfo else since.replace(tzinfo=UTC)
    try:
        answer = carrier.read(
            sessions.transaction,
            tenant_id,
            connection,
            _READ,
            {"since": since.isoformat()},
        )
    except LookupError:
        return JobOutcome(detail="the server did not answer", counters={})
    with sessions.transaction() as db:
        new = keep(db, tenant_id, connection, list(answer.get("devices") or ()))
    return JobOutcome(detail=f"listed {new}", counters={"new": new})
