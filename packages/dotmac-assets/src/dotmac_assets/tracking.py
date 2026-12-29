"""Composed beside assets, the integrator and positioning: the positions of
vehicles with a tracker are asked of the one tracking connection, kept as long
as the company says, and shown to whoever may see where vehicles are.

Off at the start. What was not read is said so; it never reads as standing
still."""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
    capability_registry,
)
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.device_sessions import DeviceBusy, session_slot
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.planes import bindings, installations
from dotmac_integration.query_contract import (
    QueryInvocationError,
    QueryPreparationError,
    execute_prepared_query,
    prepare_query,
)
from dotmac_integration.spi import QueryStatus
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.module_absence import away
from dotmac_kernel.modules import ModuleManifest, ModulePlane
from dotmac_kernel.settings_models import DomainSettingHistory, SettingChangeAction
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.work_calendar import WorkCalendar, calendar_for
from dotmac_positioning.contracts import (
    CollectionGrantInput,
    ObservationInput,
    ObservationPolicy,
    SourceAssignmentInput,
    TrailPoint,
)
from dotmac_positioning.service import (
    assign_source,
    create_tracked_unit,
    get_trail,
    grant_collection,
    prune_observations,
    record_observations,
)

from dotmac_assets.models import Vehicle
from dotmac_assets.settings import (
    SETTINGS_DOMAIN,
    TRACKING_KEEP_DAYS,
    TRACKING_ON,
    TRACKING_OUTSIDE_HOURS,
    TRACKING_STOP_MINUTES,
)
from dotmac_assets.vehicle_positions import VEHICLE_POSITIONS_POINT

_LOG: Final = logging.getLogger(__name__)

CAPABILITY_ID: Final = "vehicle.tracking.positions.v1"
_SOURCE: Final = "vehicle_tracker"
_PURPOSE: Final = "vehicle_tracking"
#: A read after a gap goes back no further than this, and never past where
#: reading this tracker began.
_LOOK_BACK: Final = timedelta(hours=24)
_OVERLAP: Final = timedelta(minutes=30)
_MAX_BATCH: Final = 5000
#: The tracker's permission has no end of its own: the setting stops the reading.
_SINCE: Final = datetime(2000, 1, 1, tzinfo=UTC)
_UNTIL: Final = datetime(9999, 1, 1, tzinfo=UTC)
_POLICY: Final = ObservationPolicy(
    max_batch_size=_MAX_BATCH,
    max_future_skew=timedelta(minutes=5),
    max_accuracy_m=1000.0,
)
#: A step shorter than this is the tracker wavering, not the vehicle moving.
_MOVED_M: Final = 50.0

_TEXT: dict[str, Any] = {"type": "string", "minLength": 1}
_NUMBER: dict[str, Any] = {"type": "number"}
#: The shape a tracking connector answers. A published schema is never edited:
#: a change is a new ``.vN`` id.
COMMAND_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["unique_id", "from", "to"],
    "properties": {"unique_id": _TEXT, "from": _TEXT, "to": _TEXT},
}
OBSERVATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["positions"],
    "properties": {
        "from": _TEXT,
        "to": _TEXT,
        "positions": {
            "type": "array",
            "maxItems": _MAX_BATCH,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "provider_position_ref",
                    "observed_at",
                    "latitude",
                    "longitude",
                    "valid",
                ],
                "properties": {
                    "provider_position_ref": _TEXT,
                    "provider_device_ref": _TEXT,
                    "observed_at": _TEXT,
                    "received_at": _TEXT,
                    "latitude": _NUMBER,
                    "longitude": _NUMBER,
                    "valid": {"type": "boolean"},
                    "speed": _NUMBER,
                    "course": _NUMBER,
                    "altitude": _NUMBER,
                    "accuracy": _NUMBER,
                },
            },
        },
    },
}


def positions_contract(application: str) -> CapabilityContract:
    """What an app that tracks vehicles declares among its contracts."""
    return CapabilityContract(
        capability_id=CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="assets"),
        summary="read a tracked vehicle's positions for a stretch of time",
        command_schema=COMMAND_SCHEMA,
        observation_schema=OBSERVATION_SCHEMA,
    )


def _working(calendar: WorkCalendar, at: datetime) -> bool:
    local = at.astimezone(calendar.zone)
    minute = local.hour * 60 + local.minute
    return (
        calendar.is_working(local.date())
        and calendar.day_start <= minute < calendar.day_end
    )


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _wire(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _bindings(db: Any, tenant_id: UUID) -> list[UUID]:
    held, bound = installations(tenant_id), bindings(tenant_id)
    return list(
        db.scalars(
            sa.select(bound.id)
            .join(held, held.id == bound.installation_id)
            .where(
                held.tenant_id == tenant_id,
                held.state == "enabled",
                bound.capability_id == CAPABILITY_ID,
                bound.state == "enabled",
            )
        )
    )


def _no_connection(found: Sequence[UUID]) -> str:
    return "no tracking connection" if not found else "several tracking connections"


def _declared(application: str) -> list[CapabilityContract]:
    return [positions_contract(application)]


def _keep(
    db: Any,
    tenant_id: UUID,
    vehicle: Vehicle,
    positions: Sequence[Mapping[str, Any]],
    now: datetime,
    since: datetime,
) -> None:
    scope = TenantScope(tenant_id)
    ref = str(vehicle.tracker_ref)
    create_tracked_unit(db, scope=scope, tracked_unit_id=vehicle.id, now=now)
    calendar = calendar_for(db, tenant_id)
    every_hour = bool(resolve(db, TRACKING_OUTSIDE_HOURS, tenant_id=tenant_id))
    seen: list[ObservationInput] = []
    for item in positions:
        at = _instant(item["observed_at"])
        # nothing from before what was asked for, whatever the tracker answers
        if at < since or not item["valid"]:
            continue
        if not (every_hour or _working(calendar, at)):
            continue
        seen.append(
            ObservationInput(
                client_observation_id=uuid.uuid5(
                    vehicle.id, str(item["provider_position_ref"])
                ),
                source=_SOURCE,
                source_unit_ref=ref,
                latitude=float(item["latitude"]),
                longitude=float(item["longitude"]),
                accuracy_m=float(item.get("accuracy", 0.0)),
                captured_at=at,
            )
        )
    if not seen:
        return
    # one tracker, one vehicle from here on; a moved tracker is refused below
    assign_source(
        db,
        scope=scope,
        assignment=SourceAssignmentInput(
            assignment_id=uuid.uuid5(vehicle.id, ref),
            tracked_unit_id=vehicle.id,
            source=_SOURCE,
            source_unit_ref=ref,
            assigned_at=_SINCE,
        ),
    )
    # one permission a vehicle and tracker, asked again word for word each
    # time, so that rows don't pile up
    grant_collection(
        db,
        scope=scope,
        grant=CollectionGrantInput(
            grant_id=uuid.uuid5(vehicle.id, f"{_PURPOSE}:{ref}"),
            tracked_unit_id=vehicle.id,
            purpose=_PURPOSE,
            granted_at=_SINCE,
            expires_at=_UNTIL,
        ),
    )
    record_observations(
        db,
        scope=scope,
        tracked_unit_id=vehicle.id,
        purpose=_PURPOSE,
        policy=_POLICY,
        received_at=now,
        observations=tuple(seen),
    )


def _not_read(sessions: Any, tenant_id: UUID, ids: Sequence[UUID], why: str) -> None:
    with sessions.transaction() as db:
        for vehicle_id in ids:
            vehicle = db.get(Vehicle, vehicle_id)
            if vehicle is not None and vehicle.tenant_id == tenant_id:
                vehicle.positions_note = why


def _switched_on(db: Any, tenant_id: UUID, binding: UUID) -> list[datetime]:
    """When the tracking connection was last switched on. Pausing clears the
    time and resuming sets a new one."""
    bound = db.get(bindings(tenant_id), binding)
    if bound is None:
        return []
    held = db.get(installations(tenant_id), bound.installation_id)
    return [
        at if at.tzinfo else at.replace(tzinfo=UTC)
        for at in (bound.enabled_at, held.enabled_at if held else None)
        if at is not None
    ]


def _floor(db: Any, tenant_id: UUID, binding: UUID) -> datetime | None:
    """Nothing from before this is asked for or kept: the last change of what
    may be read (this company's or the installation's), the last return of this
    module or one it needs, and the last time the connection was switched on.
    Off and on again between two runs shows here."""
    history = DomainSettingHistory
    changed = db.scalar(
        sa.select(sa.func.max(history.changed_at)).where(
            sa.or_(history.tenant_id == tenant_id, history.tenant_id.is_(None)),
            history.domain == str(SETTINGS_DOMAIN),
            history.key.in_((TRACKING_ON.key, TRACKING_OUTSIDE_HOURS.key)),
            # a save of the same value changes nothing
            sa.or_(
                history.action != SettingChangeAction.update,
                history.value_before.is_distinct_from(history.value_after),
            ),
        )
    )
    if changed is not None and changed.tzinfo is None:
        changed = changed.replace(tzinfo=UTC)
    times = [changed] if changed is not None else []
    for code in (module.code, *module.joins):
        back = away(db, code)[1]
        if back:
            times.append(_instant(back))
    times += _switched_on(db, tenant_id, binding)
    return max(times, default=None)


def _read_one(sessions: Any, tenant_id: UUID, vehicle_id: UUID, binding: UUID) -> bool:
    now = datetime.now(UTC)
    registry = connector_registry()
    try:
        with sessions.transaction() as db:
            vehicle = db.get(Vehicle, vehicle_id)
            if vehicle is None or not vehicle.tracker_ref:
                return False
            # switched off during this run: the vehicles still to come wait
            if not resolve(db, TRACKING_ON, tenant_id=tenant_id):
                return False
            ref = vehicle.tracker_ref
            read = vehicle.positions_read_at
            if read is None:
                # switched on just now, or another tracker: from now on
                began = since = now
            else:
                began = vehicle.positions_from or read
                # a little again: a tracker may deliver late, doubles are dropped
                since = max(read - _OVERLAP, began, now - _LOOK_BACK)
            floor = _floor(db, tenant_id, binding)
            if floor is not None:
                since, began = max(since, floor), max(began, floor)
            prepared = prepare_query(
                db,
                binding,
                {
                    "unique_id": ref,
                    "from": _wire(since),
                    # a first read starts now, and an empty span is refused
                    "to": _wire(max(now, since + timedelta(seconds=1))),
                },
                registry=registry,
                capability_registry=capability_registry(),
                tenant_id=tenant_id,
            )
        plugin = registry.plugin(prepared.connector_key)
        with running_in_task(), session_slot(plugin, prepared.installation_id, "read"):
            result = execute_prepared_query(
                prepared,
                registry=registry,
                capability_registry=capability_registry(),
            )
        if result.status is not QueryStatus.SUCCEEDED:
            _not_read(sessions, tenant_id, [vehicle_id], result.status.value)
            return False
        with sessions.transaction() as db:
            vehicle = db.get(Vehicle, vehicle_id)
            if vehicle is None or vehicle.tracker_ref != ref:
                return False
            positions = (result.observation or {})["positions"]
            _keep(db, tenant_id, vehicle, positions, now, since)
            vehicle.positions_read_at, vehicle.positions_note = now, None
            vehicle.positions_from = began
    except (
        DeviceBusy,
        QueryPreparationError,
        QueryInvocationError,
        LookupError,
        ValueError,
    ) as exc:
        # the kind of fault only: a message could quote a place or a secret
        _LOG.warning("vehicle positions not read: %s", type(exc).__name__)
        _not_read(sessions, tenant_id, [vehicle_id], type(exc).__name__)
        return False
    return True


def forget_positions(sessions: Any, scope: object, context: Any) -> None:
    """Delete what is older than the company keeps; a legal hold stops it. Its
    own job, which no switch holds back and which never asks the tracker."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        keep = timedelta(days=resolve(db, TRACKING_KEEP_DAYS, tenant_id=tenant_id))
        every = db.scalars(sa.select(Vehicle.id).where(Vehicle.tenant_id == tenant_id))
        prune_observations(
            db,
            scope=TenantScope(tenant_id),
            received_before=datetime.now(UTC) - keep,
            tracked_unit_ids=frozenset(every),
            forget_current=True,
        )


def read_positions(sessions: Any, scope: object, context: Any) -> None:
    """If switched on, ask for each tracked vehicle."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        tracked = list(
            db.scalars(
                sa.select(Vehicle.id).where(
                    Vehicle.tenant_id == tenant_id,
                    Vehicle.tracker_ref.is_not(None),
                    Vehicle.status != "disposed",
                )
            )
        )
        if not resolve(db, TRACKING_ON, tenant_id=tenant_id):
            # switched on again, reading starts from then
            for vehicle in db.scalars(
                sa.select(Vehicle).where(
                    Vehicle.tenant_id == tenant_id,
                    Vehicle.positions_read_at.is_not(None),
                )
            ):
                vehicle.positions_read_at = vehicle.positions_from = None
            return
        found = _bindings(db, tenant_id)
    if len(found) != 1:
        _not_read(sessions, tenant_id, tracked, _no_connection(found))
        return
    for vehicle_id in tracked:
        _read_one(sessions, tenant_id, vehicle_id, found[0])


def _metres(a: TrailPoint, b: TrailPoint) -> float:
    lat_a, lat_b = math.radians(a.latitude), math.radians(b.latitude)
    half_lat = (lat_b - lat_a) / 2
    half_lon = math.radians(b.longitude - a.longitude) / 2
    h = (
        math.sin(half_lat) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(half_lon) ** 2
    )
    return 2 * 6_371_000.0 * math.asin(math.sqrt(h))


@dataclass(frozen=True, slots=True)
class Trip:
    started: datetime
    ended: datetime
    metres: float


def trips_of(points: Sequence[TrailPoint], stop: timedelta) -> list[Trip]:
    """Runs of movement, oldest first; standing for ``stop`` ends one."""
    trips: list[Trip] = []
    if not points:
        return trips
    at = points[0]
    for point in points[1:]:
        moved = _metres(at, point)
        if moved < _MOVED_M:
            continue
        # started where it last stood, unless the gap is a stop of its own
        started = at.captured_at
        if trips and started - trips[-1].ended < stop:
            last = trips.pop()
            trips.append(Trip(last.started, point.captured_at, last.metres + moved))
        else:
            if point.captured_at - started >= stop:
                started = point.captured_at
            trips.append(Trip(started, point.captured_at, moved))
        at = point
    return trips


class _Positions:
    def lines(self, ctx: ListContext, vehicle: Vehicle) -> list[tuple[str, str]]:
        tenant_id = ctx.tenant_id
        calendar = calendar_for(ctx.db, tenant_id)
        every = bool(resolve(ctx.db, TRACKING_OUTSIDE_HOURS, tenant_id=tenant_id))

        def clock(at: datetime) -> str:
            return at.astimezone(calendar.zone).strftime("%d %b %H:%M")

        out: list[tuple[str, str]] = []
        read_at = vehicle.positions_read_at
        if not resolve(ctx.db, TRACKING_ON, tenant_id=tenant_id):
            out.append(("Not read", "Reading positions is switched off"))
        elif len(found := _bindings(ctx.db, tenant_id)) != 1:
            out.append(("Not read", _no_connection(found)))
        elif vehicle.positions_note or read_at is None:
            since = f"since {clock(read_at)}" if read_at else "yet"
            why = vehicle.positions_note or "not asked yet"
            out.append(("Not read", f"Not read {since}: {why}"))
        points = [
            point
            for point in reversed(
                get_trail(
                    ctx.db,
                    scope=TenantScope(tenant_id),
                    tracked_unit_id=vehicle.id,
                    limit=_MAX_BATCH,
                )
            )
            if every or _working(calendar, point.captured_at)
        ]
        if not points:
            if read_at:
                day = company_day(ctx.db, tenant_id, read_at)
                out.append(("Last read", f"{day:%d %b %Y}, no position kept"))
            return out
        last = points[-1]
        out.append(
            (
                "Last position",
                f"{last.latitude:.5f}, {last.longitude:.5f} "
                f"at {clock(last.captured_at)}",
            )
        )
        today = company_day(ctx.db, tenant_id, ctx.now)
        stop = timedelta(
            minutes=resolve(ctx.db, TRACKING_STOP_MINUTES, tenant_id=tenant_id)
        )
        trips = trips_of(
            [
                p
                for p in points
                if company_day(ctx.db, tenant_id, p.captured_at) == today
            ],
            stop,
        )
        total = sum(trip.metres for trip in trips)
        out.append(("Distance today", f"{total / 1000:.1f} km"))
        out += [
            (
                "Trip",
                f"{clock(t.started)} to {clock(t.ended)}, {t.metres / 1000:.1f} km",
            )
            for t in trips
        ]
        return out


module = ModuleManifest(
    code="assets_tracking",
    version="0.1.0",
    core=False,
    joins=("assets", "integration", "positioning"),
    # the handler is the assets module's own code
    job_package="dotmac_assets",
    effects=("none",),
    contributions=(
        Contribution(
            VEHICLE_POSITIONS_POINT,
            Partner("tracking", _Positions()),
        ),
        # what the administrator sets a tracking connection up for
        Contribution(
            "integration.capability_contracts",
            Partner("assets_tracking", _declared),
        ),
    ),
    jobs=(
        JobSpec(
            code="read_vehicle_positions",
            handler="dotmac_assets.tracking:read_positions",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=300,
            min_interval_seconds=60,
            max_interval_seconds=86_400,
            hard_limit_seconds=300,
            description="Read tracked vehicles' positions.",
        ),
        JobSpec(
            code="forget_vehicle_positions",
            handler="dotmac_assets.tracking:forget_positions",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=3600,
            min_interval_seconds=60,
            max_interval_seconds=86_400,
            hard_limit_seconds=300,
            even_off=True,
            description="Delete vehicle positions kept past their days.",
        ),
    ),
)

__all__ = [
    "CAPABILITY_ID",
    "forget_positions",
    "module",
    "positions_contract",
    "read_positions",
    "trips_of",
]
