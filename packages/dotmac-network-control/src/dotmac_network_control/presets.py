"""Named values given to many customer devices behind one ACS.

Nothing is sent by asking which devices match, and nothing at all unless
switched on. Applying asks a question, is refused above the number set, wishes
the values in a part of its own on each matching device and then sends them as a
group change: one device alone, then a few at a time, and the first failure or
the stop button ends it. Taking a preset back changes nothing already sent.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from dotmac_network_control import desired, kinds, settings
from dotmac_network_control.models import (
    OPEN_STATES,
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DevicePreset,
    DevicePresetDevice,
    DeviceRollout,
    DeviceSection,
    RolloutStatus,
)
from dotmac_network_control.sections import section_of

WRITER: Final = "preset"
FINDING: Final = "finding"
FOUND: Final = "found"
APPLYING: Final = "applying"
APPLIED: Final = "applied"
STOPPED: Final = "stopped"
_READ: Final = "acs.parameter.read.v1"


class PresetError(ValueError):
    pass


def section_name(preset_id: UUID) -> str:
    return f"preset:{preset_id.hex}"


def check_values(values: Any) -> None:
    """The same form as a customer device's values; no password among them."""
    section_of(section_name(UUID(int=0))).check(values)


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)


def _set_state(preset: DevicePreset, state: str) -> None:
    preset.state = state


def _mark(row: DevicePresetDevice, state: str) -> None:
    row.state = state


def _held(db: Session, tenant_id: UUID, preset_id: UUID) -> DevicePreset:
    preset = db.scalar(
        select(DevicePreset)
        .where(DevicePreset.tenant_id == tenant_id, DevicePreset.id == preset_id)
        .with_for_update()
    )
    if preset is None:
        raise PresetError("record not found")
    return preset


def _rows(
    db: Session, tenant_id: UUID, preset_id: UUID, state: str
) -> list[DevicePresetDevice]:
    return list(
        db.scalars(
            select(DevicePresetDevice)
            .where(
                DevicePresetDevice.tenant_id == tenant_id,
                DevicePresetDevice.preset_id == preset_id,
                DevicePresetDevice.state == state,
            )
            .order_by(DevicePresetDevice.device_ref)
        )
    )


def matching(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, int]:
    """How many devices match, for the list and the preset's page."""
    return _counted(db, scope, ids, "match")


def not_reached(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, int]:
    """Matching devices that did not answer and so were not changed."""
    return _counted(db, scope, ids, "not_reached")


def _counted(db: Session, scope: Any, ids: Any, state: str) -> dict[UUID, int]:
    found = dict(
        db.execute(
            select(DevicePresetDevice.preset_id, func.count())
            .where(
                DevicePresetDevice.tenant_id == scope.tenant_id,
                DevicePresetDevice.preset_id.in_(list(ids)),
                DevicePresetDevice.state == state,
            )
            .group_by(DevicePresetDevice.preset_id)
        ).all()
    )
    return {preset_id: int(found.get(preset_id, 0)) for preset_id in ids}


def _parts(db: Session, tenant_id: UUID, preset_id: UUID) -> list[DeviceSection]:
    """The preset's parts that still wish something."""
    return list(
        db.scalars(
            select(DeviceSection)
            .where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.section == section_name(preset_id),
                DeviceSection.wanted != "",
            )
            .with_for_update()
        )
    )


def _let_go(part: DeviceSection) -> None:
    """Nothing is wished any more, so nothing differs and nothing is in the way
    of the device's other values."""
    part.wanted = ""
    part.difference = part.applied = part.look_failed = None
    part.look_asked = False


def _busy(db: Session, tenant_id: UUID, states: tuple) -> set[UUID]:
    return set(
        db.scalars(
            select(DeviceChange.section_id).where(
                DeviceChange.tenant_id == tenant_id, DeviceChange.state.in_(states)
            )
        )
    )


def _release(db: Session, tenant_id: UUID, preset: DevicePreset) -> None:
    """A part is let go once no change of it is open: it was done, it failed
    with its group, or there was nothing to change."""
    open_on = _busy(db, tenant_id, OPEN_STATES)
    for part in _parts(db, tenant_id, preset.id):
        if part.id not in open_on:
            _let_go(part)


def _stop_group(db: Session, tenant_id: UUID, preset: DevicePreset, why: str) -> None:
    if preset.rollout_id is None:
        return
    rollout = db.get(DeviceRollout, preset.rollout_id)
    if rollout is not None and rollout.state is RolloutStatus.RUNNING:
        desired.stop_rollout(db, tenant_id=tenant_id, rollout_id=rollout.id, why=why)


def find(db: Session, *, tenant_id: UUID, preset_id: UUID) -> None:
    """Ask which devices match. With nothing to compare, every device in service
    behind that ACS does."""
    preset = _held(db, tenant_id, preset_id)
    if preset.retired_on is not None:
        raise PresetError("it is retired")
    if preset.state in (FINDING, APPLYING):
        raise PresetError("it is busy")
    _stop_group(db, tenant_id, preset, "devices asked for again")
    db.execute(
        delete(DevicePresetDevice).where(
            DevicePresetDevice.tenant_id == tenant_id,
            DevicePresetDevice.preset_id == preset.id,
        )
    )
    compare = bool(preset.match_path)
    for access in db.scalars(
        select(DeviceAccess).where(
            DeviceAccess.tenant_id == tenant_id,
            DeviceAccess.device_type.in_(kinds.codes("home")),
            DeviceAccess.connection == preset.connection,
            DeviceAccess.custody == Custody.OK,
        )
    ):
        db.add(
            DevicePresetDevice(
                tenant_id=tenant_id,
                preset_id=preset.id,
                access_id=access.id,
                device_ref=access.device_ref,
                state="to_check" if compare else "match",
            )
        )
    preset.rollout_id = None
    _set_state(preset, FINDING if compare else FOUND)
    db.flush()


def choose_connection(
    db: Session, *, tenant_id: UUID, preset_id: UUID, connection: str
) -> None:
    """Another device server for this preset. Its devices are asked for again."""
    preset = _held(db, tenant_id, preset_id)
    if preset.retired_on is not None:
        raise PresetError("it is retired")
    if preset.state in (FINDING, APPLYING):
        raise PresetError("it is busy")
    preset.connection = connection
    find(db, tenant_id=tenant_id, preset_id=preset_id)


def apply(
    db: Session, *, tenant_id: UUID, preset_id: UUID, actor_ref: str, now: datetime
) -> None:
    preset = _held(db, tenant_id, preset_id)
    if not _setting(db, tenant_id, settings.DEVICE_PRESETS):
        raise PresetError("off")
    if preset.retired_on is not None:
        raise PresetError("it is retired")
    if preset.state != FOUND:
        raise PresetError("find the devices first")
    found = _rows(db, tenant_id, preset.id, "match")
    if not found:
        raise PresetError("no device matches")
    if len(found) > int(_setting(db, tenant_id, settings.PRESET_DEVICES_AT_MOST)):
        raise PresetError("more devices than one preset may change")
    values = json.loads(preset.parameters)
    # a device of an earlier run that no longer matches is not in this group
    matched = {row.access_id for row in found}
    for part in _parts(db, tenant_id, preset.id):
        if part.access_id not in matched:
            _let_go(part)
    for row in found:
        desired.set_wanted(
            db,
            tenant_id=tenant_id,
            access_id=row.access_id,
            section=section_name(preset.id),
            wanted=values,
            writer=WRITER,
            actor_ref=actor_ref,
            now=now,
        )
    preset.asked_by = actor_ref[:200]
    _set_state(preset, APPLYING)
    db.flush()


def stop(db: Session, *, tenant_id: UUID, preset_id: UUID) -> None:
    """Nothing more is sent. What a device already took stays on it."""
    preset = _held(db, tenant_id, preset_id)
    if preset.state not in (FINDING, FOUND, APPLYING, APPLIED):
        raise PresetError("there is nothing to stop")
    _stop_group(db, tenant_id, preset, "preset stopped")
    # one already on its way keeps its wish until it has ended
    out = _busy(db, tenant_id, (ChangeStatus.WAITING, ChangeStatus.UNKNOWN))
    for part in _parts(db, tenant_id, preset.id):
        if part.id not in out:
            _let_go(part)
    _set_state(preset, STOPPED)
    db.flush()


def _check(open_session: Any, carrier: Any, tenant_id: UUID) -> int:
    """Read the value that says whether a device matches. Reads only."""
    with open_session() as db:
        due = [
            (
                row.id,
                access.connection,
                access.remote_ref,
                preset.match_path,
                preset.match_value,
            )
            for row, preset, access in db.execute(
                select(DevicePresetDevice, DevicePreset, DeviceAccess)
                .join(DevicePreset, DevicePreset.id == DevicePresetDevice.preset_id)
                .join(DeviceAccess, DeviceAccess.id == DevicePresetDevice.access_id)
                .where(
                    DevicePresetDevice.tenant_id == tenant_id,
                    DevicePresetDevice.state == "to_check",
                    DevicePreset.state == FINDING,
                )
                .limit(desired.BATCH)
            )
        ]
    for row_id, connection, remote, path, value in due:
        try:
            said = carrier.read(
                open_session,
                tenant_id,
                connection,
                _READ,
                {"device": remote, "paths": [path], "refresh": False},
            )
            held = str(said["values"][path]["value"])
            state = "match" if held == value else "other"
        except (LookupError, KeyError, TypeError):
            state = "unreadable"
        with open_session() as db:
            row = db.get(DevicePresetDevice, row_id)
            if row is not None and row.state == "to_check":
                _mark(row, state)
    with open_session() as db:
        for preset in db.scalars(
            select(DevicePreset).where(
                DevicePreset.tenant_id == tenant_id, DevicePreset.state == FINDING
            )
        ):
            if not _rows(db, tenant_id, preset.id, "to_check"):
                _set_state(preset, FOUND)
    return len(due)


def _plan(db: Session, tenant_id: UUID, preset: DevicePreset, now: datetime) -> int:
    """Make the group change once every device was looked at."""
    parts = list(
        db.scalars(
            select(DeviceSection).where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.section == section_name(preset.id),
                DeviceSection.wanted != "",
            )
        )
    )
    if any(part.look_asked for part in parts):
        return 0
    silent = {part.access_id for part in parts if part.seen_at is None}
    for row in _rows(db, tenant_id, preset.id, "match"):
        if row.access_id in silent:
            _mark(row, "not_reached")
    for part in parts:
        if part.access_id in silent:
            _let_go(part)
    if not any(part.difference for part in parts):
        _set_state(preset, APPLIED)
        return 0
    try:
        with db.begin_nested():
            preset.rollout_id = desired.start_rollout(
                db,
                tenant_id=tenant_id,
                name=preset.name,
                section=section_name(preset.id),
                requested_by=str(preset.asked_by),
                now=now,
            )
    except desired.DeviceError:
        # a look too old, or a device busy with another change: look again
        for part in parts:
            if part.difference:
                desired.ask_look(db, tenant_id=tenant_id, section_id=part.id)
        return 0
    _set_state(preset, APPLIED)
    return 1


def run(open_session: Any, carrier: Any, tenant_id: UUID, now: datetime) -> int:
    done = _check(open_session, carrier, tenant_id)
    with open_session() as db:
        on = _setting(db, tenant_id, settings.DEVICE_PRESETS)
        for preset in db.scalars(
            select(DevicePreset)
            .where(
                DevicePreset.tenant_id == tenant_id,
                DevicePreset.state.in_((APPLYING, APPLIED, STOPPED)),
            )
            .with_for_update()
        ):
            if not on and preset.state != STOPPED:
                stop(db, tenant_id=tenant_id, preset_id=preset.id)
            elif preset.state != APPLYING:
                _release(db, tenant_id, preset)
        if not on:
            return done
        for preset in db.scalars(
            select(DevicePreset)
            .where(DevicePreset.tenant_id == tenant_id, DevicePreset.state == APPLYING)
            .with_for_update()
        ):
            done += _plan(db, tenant_id, preset, now)
    return done


__all__ = [
    "PresetError",
    "apply",
    "check_values",
    "find",
    "matching",
    "not_reached",
    "run",
    "section_name",
    "stop",
]
