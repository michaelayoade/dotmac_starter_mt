"""What has been written to an OLT, and saving it.

A change counts once it is read back. The OLT is then saved once, at the end of
the run, and only when everything written since the last save was read back.
A change still queued holds the save back only for a few minutes after the
last write, so a full hourly limit doesn't leave the OLT unsaved.
The connector refuses to save where the OLT holds changes not made from here.
Until saved the OLT says so, and after a while it is shown as trouble.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.display import company_day
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_network_control import kinds, sending, settings
from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRestart,
    DeviceSection,
)

SAVE: Final = "config.save"
NOT_PROVEN: Final = "nothing is written: no recording proves this model"
NOT_SAVED: Final = "not saved"
SAVED: Final = "saved"
HALF_DONE: Final = "registered, no service"
_ELSEWHERE: Final = re.compile(r"serial_elsewhere_(\d+)_(\d+)_(\d+)_(\d+)")
_WORDS: Final = {
    "no_recording": NOT_PROVEN,
    "invalid_step": "this kind of change is not built yet",
    "registered_no_service": HALF_DONE,
    "serial_elsewhere": "the serial is registered at another place",
    "other_version": "the OLT is not the model or version the connection names",
    "place_taken": "another device is registered there",
    "other_service_port": "it has another service port",
    "no_write_login": "the connection has no account that writes",
    "others_unsaved": "the OLT holds changes not made from here",
}


def refusal(code: str) -> str:
    if found := _ELSEWHERE.fullmatch(code):
        frame, slot, port, number = found.groups()
        return f"the serial is registered at {frame}/{slot}/{port} {number}"
    return _WORDS.get(code, code)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _checked_today(access: DeviceAccess, now: datetime) -> bool:
    at = access.config_checked_at
    return at is not None and company_day(
        object_session(access), access.tenant_id, _aware(at)
    ) == company_day(object_session(access), access.tenant_id, now)


def kept_today(access: DeviceAccess, now: datetime) -> bool:
    return _checked_today(access, now) and not access.config_failed


def keeping_failed(access: DeviceAccess, now: datetime) -> bool:
    return _checked_today(access, now) and bool(access.config_failed)


def written(
    db: Session,
    access: DeviceAccess,
    section: DeviceSection,
    change: DeviceChange,
    ended: str,
    why: str,
    now: datetime,
) -> None:
    """Once, when a handed-over change ends."""
    half = why == "registered_no_service"
    if why == "no_recording":
        access.writing = NOT_PROVEN
        return
    if half:
        accepts = json.loads(change.steps).get("accepts") or {}
        section.applied = json.dumps(
            {name: accepts[name] for name in ("line_profile", "service_profile")}
        )
    # a lost answer may have been written
    if half or ended in ("done", "unknown"):
        access.unsaved_since = access.unsaved_since or now
        access.writing = NOT_SAVED


def _ended(row: DeviceRestart, state: str, because: str = "") -> None:
    row.state = state
    row.because = because[:120] or None


def _save(db: Session, carrier: Any, access: DeviceAccess, row: DeviceRestart) -> None:
    capability, command_id = sending.OLT_CHANGE, f"device-restart:{row.id}"
    why = sending.gate(db, row.tenant_id, access.connection, capability, command_id)
    if why:
        return _ended(row, "not_sent", why)
    step = {"device_address": access.address} if access.address else {}
    try:
        row.operation_ref = carrier.send(
            db, row.tenant_id, access.connection, capability, SAVE, step, command_id
        )
        _ended(row, "waiting")
    except ValueError as exc:
        _ended(row, "not_sent", str(exc))


def _one(db: Session, carrier: Any, access: DeviceAccess, now: datetime) -> int:
    changes = db.execute(
        select(
            DeviceChange.state,
            DeviceChange.sent_at,
            DeviceChange.section_id,
            DeviceChange.reason,
        ).where(
            DeviceChange.tenant_id == access.tenant_id,
            DeviceChange.access_id == access.id,
        )
    ).all()
    # a change that wrote nothing holds no save back and is not "written"
    changes = [
        (state, at, place)
        for state, at, place, reason in changes
        if state is not ChangeStatus.NOT_SENT
        and not (state is ChangeStatus.REFUSED and reason != HALF_DONE)
    ]
    if any(state is ChangeStatus.WAITING for state, _, _ in changes):
        return 0  # one is being written
    if any(state is ChangeStatus.APPROVED for state, _, _ in changes):
        wait = timedelta(
            minutes=int(
                resolve_value(
                    db,
                    settings.NETWORK_DOMAIN,
                    settings.OLT_SAVE_WAIT_MINUTES.key,
                    tenant_id=access.tenant_id,
                )
            )
        )
        wrote = [_aware(at) for _, at, _ in changes if at is not None]
        if max(wrote, default=_aware(access.unsaved_since)) > now - wait:  # type: ignore[arg-type]
            return 0  # the run isn't over
    since = _aware(access.unsaved_since)  # type: ignore[arg-type]
    newest = db.scalar(
        select(DeviceRestart)
        .where(
            DeviceRestart.tenant_id == access.tenant_id,
            DeviceRestart.access_id == access.id,
            DeviceRestart.what == SAVE,
        )
        .order_by(DeviceRestart.asked_at.desc())
        .limit(1)
    )
    if newest is not None and newest.state == "waiting":
        ended = carrier.outcome(db, access.tenant_id, str(newest.operation_ref))
        if ended == "waiting":
            return 0
        code = carrier.why(db, access.tenant_id, str(newest.operation_ref))
        _ended(newest, ended, "" if ended == "done" else refusal(code))
        if ended == "done":
            # what was written after the save was asked isn't in it for sure
            later = [
                _aware(at)
                for _, at, _ in changes
                if at is not None and _aware(at) >= _aware(newest.asked_at)
            ]
            access.unsaved_since = min(later, default=None)
            access.writing = NOT_SAVED if later else SAVED
        else:
            access.writing = f"{NOT_SAVED}: {newest.because or ended}"[:120]
        return 0
    # a place counts by its newest change: a later one that finished it settles it
    newest_of: dict[UUID, tuple[datetime, ChangeStatus]] = {}
    for state, at, place in changes:
        if at is not None and (
            place not in newest_of or _aware(at) > newest_of[place][0]
        ):
            newest_of[place] = (_aware(at), state)
    sent = [(state, at) for at, state in newest_of.values()]
    if any(
        state is not ChangeStatus.DONE and at >= since - timedelta(minutes=5)
        for state, at in sent
    ):
        access.writing = f"{NOT_SAVED}: not everything was read back"
        return 0
    last = max((at for _, at in sent), default=since)
    if newest is not None and _aware(newest.asked_at) >= last:
        return 0  # tried since the last write; a new write tries again
    row = DeviceRestart(
        id=uuid4(),
        tenant_id=access.tenant_id,
        access_id=access.id,
        what=SAVE,
        why="after changes",
        asked_by="automatic",
        asked_at=now,
        state="asked",
    )
    db.add(row)
    db.flush()
    _save(db, carrier, access, row)
    if row.state != "waiting":
        access.writing = f"{NOT_SAVED}: {row.because}"[:120]
    return int(row.state == "waiting")


def run(open_session: Any, carrier: Any, tenant_id: UUID, now: datetime) -> int:
    """Save each OLT whose run is over. One transaction per OLT."""
    with open_session() as db:
        olts = list(
            db.execute(
                select(DeviceAccess.id, DeviceAccess.unsaved_since).where(
                    DeviceAccess.tenant_id == tenant_id,
                    DeviceAccess.device_type.in_(kinds.codes("olt")),
                    DeviceAccess.custody == Custody.OK,
                    DeviceAccess.unsaved_since.is_not(None)
                    | DeviceAccess.writing.is_(None),
                )
            )
        )
    asked = 0
    for access_id, since in olts:
        with open_session() as db:
            access = db.get(DeviceAccess, access_id)
            if since is None:
                access.writing = NOT_PROVEN
                continue
            asked += _one(db, carrier, access, now)
    return asked


class UnsavedTroubles:
    """OLTs that have held unsaved changes too long, for the alarms."""

    def rising(self, db: Session, tenant_id: UUID) -> list[str]:
        minutes = int(
            resolve_value(
                db,
                settings.NETWORK_DOMAIN,
                settings.OLT_UNSAVED_MINUTES.key,
                tenant_id=tenant_id,
            )
        )
        before = datetime.now(UTC) - timedelta(minutes=minutes)
        return [
            f"Changes not saved on {device}"
            for device in db.scalars(
                select(DeviceAccess.device_ref).where(
                    DeviceAccess.tenant_id == tenant_id,
                    DeviceAccess.unsaved_since < before,
                )
            )
        ]


__all__ = [
    "HALF_DONE",
    "NOT_PROVEN",
    "NOT_SAVED",
    "SAVE",
    "SAVED",
    "UnsavedTroubles",
    "kept_today",
    "keeping_failed",
    "refusal",
    "run",
    "written",
]
