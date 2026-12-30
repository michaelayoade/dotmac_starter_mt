"""Loading firmware onto many customer devices, one first and then a few.

Off unless switched on. A firmware goes to one device; only when that one is
done do more follow, at most so many at a time. One refusal or one lost answer
stops everything still waiting for that firmware.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import kinds, sending, settings
from dotmac_network_control.models import (
    Custody,
    DeviceAccess,
    DeviceFirmware,
    DeviceRestart,
)

FIRMWARE: Final = "firmware"
CAPABILITY: Final = "acs.device.firmware.v1"
#: The job runs once a minute, and reads an order back that often.
_EVERY_SECONDS: Final = 60
_STOPPED: Final = "stopped: one device did not take it"
_BAD: Final = ("refused", "unknown")


class FirmwareError(ValueError):
    pass


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)


def _ended(row: DeviceRestart, state: str, because: str = "") -> None:
    row.state = state
    row.because = because[:120] or None


def ask(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    firmware_id: UUID,
    why: str,
    actor_ref: str,
    now: datetime,
) -> None:
    if not _setting(db, tenant_id, settings.DEVICE_FIRMWARE):
        raise FirmwareError("off")
    # locked: two asks at once would otherwise both find nothing unfinished
    access = db.scalar(
        select(DeviceAccess).where(DeviceAccess.id == access_id).with_for_update()
    )
    held = db.get(DeviceFirmware, firmware_id)
    if (
        access is None
        or access.tenant_id != tenant_id
        or access.custody is not Custody.OK
        or not kinds.of(access.device_type).home
    ):
        raise FirmwareError("not this device")
    if held is None or held.tenant_id != tenant_id or not held.is_active:
        raise FirmwareError("not this firmware")
    if not why.strip():
        raise FirmwareError("say why")
    if db.scalar(
        select(DeviceRestart.id).where(
            DeviceRestart.tenant_id == tenant_id,
            DeviceRestart.access_id == access_id,
            DeviceRestart.state.in_(("asked", "waiting")),
        )
    ):
        raise FirmwareError("one is not finished")
    db.add(
        DeviceRestart(
            tenant_id=tenant_id,
            access_id=access_id,
            what=FIRMWARE,
            why=why.strip()[:240],
            target=str(firmware_id),
            asked_by=actor_ref[:200],
            asked_at=now,
            state="asked",
        )
    )
    db.flush()


def _send(open_session: Any, carrier: Any, tenant_id: UUID, row_id: UUID) -> None:
    with open_session() as db:
        row = db.get(DeviceRestart, row_id)
        access = db.get(DeviceAccess, row.access_id)
        held = db.get(DeviceFirmware, UUID(str(row.target)))
        if access.custody is not Custody.OK:
            return _ended(row, "not_sent", "this device is not in service")
        if held is None or not held.is_active:
            return _ended(row, "not_sent", "this firmware is no longer in use")
        connection, remote = access.connection, access.remote_ref
        order = {
            "device": remote,
            "file_name": held.file_name,
            "sha256": held.sha256,
            "version_path": held.version_path,
            "wish_version": held.version,
            "observe_every_seconds": _EVERY_SECONDS,
        }
    path = order["version_path"]
    try:
        said = carrier.read(
            open_session,
            tenant_id,
            connection,
            "acs.parameter.read.v1",
            {"device": remote, "paths": [path], "refresh": False},
        )
        current = said["values"][path]["value"]
    except (LookupError, KeyError, TypeError):
        current = None
    with open_session() as db:
        row = db.get(DeviceRestart, row_id)
        if row.state != "asked":
            return None
        if current in (None, ""):
            return _ended(row, "not_sent", "the device's version could not be read")
        if str(current) == order["wish_version"]:
            return _ended(row, "not_sent", "it already has this version")
        command_id = f"device-restart:{row.id}"
        if why := sending.gate(db, tenant_id, connection, CAPABILITY, command_id):
            return _ended(row, "not_sent", why)
        try:
            row.operation_ref = carrier.send(
                db,
                tenant_id,
                connection,
                CAPABILITY,
                "firmware.download",
                {**order, "expect_version": current},
                command_id,
            )
            row.state = "waiting"
        except ValueError as exc:
            _ended(row, "not_sent", str(exc))
    return None


def _follow(db: Session, carrier: Any, tenant_id: UUID) -> None:
    for row in db.scalars(
        select(DeviceRestart).where(
            DeviceRestart.tenant_id == tenant_id,
            DeviceRestart.what == FIRMWARE,
            DeviceRestart.state == "waiting",
        )
    ):
        ended = carrier.outcome(db, tenant_id, str(row.operation_ref))
        if ended != "waiting":
            _ended(row, ended)
            if ended in _BAD:
                # at once: nothing asked for this firmware goes on
                _stop_asked(db, tenant_id, _STOPPED, row.target)


def _stop_asked(
    db: Session, tenant_id: UUID, because: str, target: str | None = None
) -> None:
    db.flush()
    wanted = select(DeviceRestart).where(
        DeviceRestart.tenant_id == tenant_id,
        DeviceRestart.what == FIRMWARE,
        DeviceRestart.state == "asked",
    )
    if target is not None:
        wanted = wanted.where(DeviceRestart.target == target)
    for row in db.scalars(wanted):
        _ended(row, "not_sent", because)


def in_hours(db: Session, tenant_id: UUID, now: datetime) -> bool:
    """A load restarts the customer's device, so only between the hours set, in
    the company's time. The same hour twice means all day."""
    first = int(_setting(db, tenant_id, settings.FIRMWARE_FROM_HOUR))
    until = int(_setting(db, tenant_id, settings.FIRMWARE_UNTIL_HOUR))
    if first == until:
        return True
    zone = resolve_value(db, SettingDomain.display, "timezone", tenant_id=tenant_id)
    hour = now.astimezone(ZoneInfo(str(zone or "UTC"))).hour
    if first < until:
        return first <= hour < until
    return hour >= first or hour < until


def turn(db: Session, tenant_id: UUID, limit: int) -> list[UUID]:
    """What may be sent now. A firmware that failed anywhere since its last
    success stops: what waits for it is not sent and has to be asked again."""
    rows = db.scalars(
        select(DeviceRestart)
        .where(DeviceRestart.tenant_id == tenant_id, DeviceRestart.what == FIRMWARE)
        .order_by(DeviceRestart.asked_at, DeviceRestart.id)
    ).all()
    by_firmware: dict[str, list[DeviceRestart]] = {}
    for row in rows:
        by_firmware.setdefault(str(row.target), []).append(row)
    due: list[UUID] = []
    loading = sum(1 for row in rows if row.state == "waiting")
    for held in by_firmware.values():
        asked = [row for row in held if row.state == "asked"]
        if not asked:
            continue
        failed = [row.asked_at for row in held if row.state in _BAD]
        # asked after the failure: a person looked and asks again, one first
        if failed:
            since = max(failed)
            for row in [row for row in asked if row.asked_at <= since]:
                _ended(row, "not_sent", _STOPPED)
            asked = [row for row in asked if row.asked_at > since]
            held = [row for row in held if row.asked_at > since]
        proven = any(row.state == "done" for row in held)
        out = any(row.state == "waiting" for row in held)
        room = max(limit - loading, 0)
        if not proven:
            room = 0 if out else min(room, 1)
        due.extend(row.id for row in asked[:room])
        loading += len(asked[:room])
    return due


def run(open_session: Any, carrier: Any, tenant_id: UUID, now: datetime) -> int:
    with open_session() as db:
        _follow(db, carrier, tenant_id)
    with open_session() as db:
        if not _setting(db, tenant_id, settings.DEVICE_FIRMWARE):
            # nothing waits to start by itself when it is switched on again
            _stop_asked(db, tenant_id, "firmware loading is switched off")
            return 0
        if not in_hours(db, tenant_id, now):
            return 0
        limit = int(_setting(db, tenant_id, settings.FIRMWARE_PER_RUN))
        due = turn(db, tenant_id, limit)
    for row_id in due:
        _send(open_session, carrier, tenant_id, row_id)
    return len(due)


__all__ = ["CAPABILITY", "FIRMWARE", "FirmwareError", "ask", "run", "turn"]
