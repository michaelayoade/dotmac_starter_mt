"""Where a new customer could be connected.

This module gives the points and, alone, measures them itself. Where another
module measures distances it contributes to ``fiber_plant.reach`` and its
answer is used instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from math import asin, cos, radians, sin, sqrt
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.places import Place
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant.contracts import PortUse, StructureKind
from dotmac_fiber_plant.models import SplitterPort, Structure, Termination
from dotmac_fiber_plant.settings import CABINET_REACH_M

Point = tuple[float, float]


def serving_points(db: Session, tenant_id: UUID) -> tuple[list[Point], list[Point]]:
    """``(known, open)``: every cabinet and splitter on the map, and those a
    customer could be joined at. No known point means there is no data."""
    at: dict[UUID, tuple[str, Point]] = {}
    for row in db.execute(
        select(Structure.id, Structure.kind, Structure.position).where(
            Structure.tenant_id == tenant_id,
            Structure.kind.in_(
                (StructureKind.CABINET.value, StructureKind.SPLITTER.value)
            ),
            Structure.position.is_not(None),
            Structure.retired_on.is_(None),
        )
    ):
        latitude, longitude = row.position.split(",")
        at[row.id] = (row.kind, (float(latitude), float(longitude)))
    ports = db.execute(
        select(SplitterPort.id, SplitterPort.structure_id).where(
            SplitterPort.tenant_id == tenant_id,
            SplitterPort.role == "output",
            SplitterPort.retired_on.is_(None),
        )
    ).all()
    used = set(
        db.scalars(
            select(Termination.port_ref).where(
                Termination.tenant_id == tenant_id,
                Termination.port_ref.is_not(None),
            )
        )
    )
    used |= {
        str(key)
        for key in db.scalars(
            select(SplitterPort.id).where(
                SplitterPort.tenant_id == tenant_id,
                SplitterPort.use != PortUse.FREE.value,
            )
        )
    }
    free = {row.structure_id for row in ports if str(row.id) not in used}
    # where no port is recorded at all, a cabinet is all that is known
    open_to = free if ports else {k for k, v in at.items() if v[0] == "cabinet"}
    return (
        [point for _, point in at.values()],
        [point for key, (_, point) in at.items() if key in open_to],
    )


#: Its entry's target is ``(db, scope, point, cabinets) -> "yes" | "no" |
#: "unknown"``.
MEASURE_POINT: Final = "fiber_plant.reach"


def _metres(a: Point, b: Point) -> float:
    lat_a, lon_a, lat_b, lon_b = map(radians, (*a, *b))
    part = sin((lat_b - lat_a) / 2) ** 2
    part += cos(lat_a) * cos(lat_b) * sin((lon_b - lon_a) / 2) ** 2
    return 2 * 6_371_000 * asin(sqrt(part))


def own_measure(
    db: Session, scope: TenantScope, point: Point, cabinets: Sequence[Point]
) -> str:
    if not cabinets:
        return "unknown"
    limit = resolve(db, CABINET_REACH_M, tenant_id=scope.tenant_id)
    nearest = min(_metres(point, cabinet) for cabinet in cabinets)
    return "yes" if nearest <= limit else "no"


def coverage(db: Session, tenant_id: UUID, place_id: UUID) -> tuple[str, str]:
    """``(reachable, reason)`` for whoever sells: yes, no or unknown. What
    can't be told is unknown, never yes."""
    position = db.scalar(
        select(Place.position).where(Place.tenant_id == tenant_id, Place.id == place_id)
    )
    if not position:
        return "unknown", "The place has no position on the map"
    latitude, longitude = position.split(",")
    return coverage_at(db, tenant_id, (float(latitude), float(longitude)))


def coverage_at(db: Session, tenant_id: UUID, point: Point) -> tuple[str, str]:
    """:func:`coverage` for a point that is not a recorded place."""
    known, free = serving_points(db, tenant_id)
    if not known:
        return "unknown", "No cabinet is recorded"
    if not free:
        return "no", "No cabinet has a free port"
    try:
        measures = active_contributions(MEASURE_POINT)
    except ContributionError:
        measures = ()
    # another module's measure first; our own is always there to fall back on
    measure = next(
        (entry.target for entry in measures if entry.code != "fiber_plant"),
        own_measure,
    )
    word = str(
        measure(db, TenantScope(tenant_id), point, free)  # type: ignore[operator]
    )
    reasons = {
        "yes": "",
        "no": "No cabinet with a free port is near enough",
    }
    if word not in reasons:
        return "unknown", "The distance could not be told"
    return word, reasons[word]


class SalesAnswer:
    """``sales.coverage``. With no cabinet recorded the fibre has no opinion."""

    def answer(
        self, db: Session, tenant_id: UUID, place_id: UUID
    ) -> tuple[str, str] | None:
        if not serving_points(db, tenant_id)[0]:
            return None
        return coverage(db, tenant_id, place_id)

    def answer_at(
        self, db: Session, tenant_id: UUID, latitude: object, longitude: object
    ) -> tuple[str, str] | None:
        if not serving_points(db, tenant_id)[0]:
            return None
        point = (float(latitude), float(longitude))  # type: ignore[arg-type]
        return coverage_at(db, tenant_id, point)


class ResellerAnswer:
    """What a reseller is told of a point: yes, no or unknown and nothing else,
    so no cabinet name or free port goes with it."""

    def answer(
        self, db: Session, scope: TenantScope, latitude: object, longitude: object
    ) -> str:
        point = (float(latitude), float(longitude))  # type: ignore[arg-type]
        return coverage_at(db, scope.tenant_id, point)[0]


__all__ = [
    "MEASURE_POINT",
    "ResellerAnswer",
    "SalesAnswer",
    "coverage",
    "coverage_at",
    "own_measure",
    "serving_points",
]
