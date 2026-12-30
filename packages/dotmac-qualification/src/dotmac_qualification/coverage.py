"""Areas where we sell, the check of a place, and asking to build there.

A check is made once and never changed. The caller owns the transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_qualification import reach
from dotmac_qualification.contracts import QualificationError
from dotmac_qualification.models import (
    BuildingRequest,
    BuildingStatus,
    CoverageAnswer,
    CoverageArea,
    CoverageCheck,
    CoverageReason,
    NetworkState,
)

_BUILDING = (NetworkState.PLANNED, NetworkState.BEING_BUILT)


def read_border(typed: str) -> list[list[list[float]]]:
    """One "latitude, longitude" per line; an empty line starts another piece."""
    pieces: list[list[list[float]]] = [[]]
    for line in typed.strip().splitlines():
        if not line.strip():
            if pieces[-1]:
                pieces.append([])
            continue
        try:
            lat, lon = (float(part) for part in line.split(","))
        except ValueError:
            raise QualificationError("a border point is latitude, longitude") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise QualificationError("a border point is outside the map")
        pieces[-1].append([lat, lon])
    pieces = [piece for piece in pieces if piece]
    if not pieces or any(len(piece) < 3 for piece in pieces):
        raise QualificationError("each piece of a border has three points or more")
    return pieces


@dataclass(frozen=True, slots=True)
class Verdict:
    answer: CoverageAnswer
    reason: CoverageReason | None = None
    area: CoverageArea | None = None


def judge(
    areas: Iterable[CoverageArea],
    point: reach.Point | None,
    *,
    technology: str | None = None,
    zone: str | None = None,
    places: frozenset[UUID] = frozenset(),
) -> Verdict:
    """The active area that goes first decides: one drawn around the point, or
    one named for one of ``places``. None: somebody has to look. Without a point
    an area with a "most km" round its border answers neither yes nor no."""
    found = [
        area
        for area in areas
        if area.is_active
        and (not zone or area.zone == zone)
        and (
            area.place_id in places
            or (point is not None and reach.inside(point, area.border))
        )
    ]
    if not found:
        return Verdict(CoverageAnswer.CHECK, CoverageReason.NO_COVERAGE)
    area = max(found, key=lambda item: item.priority)

    def no(reason: CoverageReason) -> Verdict:
        return Verdict(CoverageAnswer.NO, reason, area)

    # decided, not measured: said with or without a point
    if not area.serviceable:
        return no(CoverageReason.NOT_SOLD_HERE)
    if point is None and area.max_km is not None and area.border:
        return Verdict(CoverageAnswer.CHECK, None, area)  # nothing to measure from
    if (
        point is not None
        and area.max_km is not None
        and area.border
        and not reach.within_area_distance(point, area.border, area.max_km)
    ):
        return no(CoverageReason.TOO_FAR)
    allowed = {part.strip().lower() for part in (area.technologies or "").split(",")}
    allowed.discard("")
    if technology and allowed and technology.strip().lower() not in allowed:
        return no(CoverageReason.TECHNOLOGY)
    if area.network in _BUILDING:
        return Verdict(CoverageAnswer.MUST_BE_BUILT, CoverageReason.NOT_BUILT_YET, area)
    if area.network == NetworkState.NOT_PLANNED:
        return no(CoverageReason.NOT_BUILT_YET)
    if not area.has_room:
        return no(CoverageReason.NO_CAPACITY)
    return Verdict(CoverageAnswer.YES, None, area)


def check_place(
    db: Session,
    *,
    scope: TenantScope,
    latitude: Decimal,
    longitude: Decimal,
    technology: str | None = None,
    zone: str | None = None,
    address_id: UUID | None = None,
    fibre_points: Iterable[reach.Point] | None = None,
    check_id: UUID | None = None,
    at: datetime | None = None,
) -> CoverageCheck:
    point = (float(latitude), float(longitude))
    areas = db.scalars(
        select(CoverageArea).where(CoverageArea.tenant_id == scope.tenant_id)
    ).all()
    verdict = judge(areas, point, technology=technology, zone=zone)
    distance, reachable = None, None
    if fibre_points is not None:
        distance, reachable = reach.fibre_reach(db, scope, point, fibre_points)
    row = CoverageCheck(
        id=check_id or uuid4(),
        tenant_id=scope.tenant_id,
        latitude=latitude,
        longitude=longitude,
        technology=technology,
        area_id=verdict.area.id if verdict.area else None,
        answer=verdict.answer,
        reason=verdict.reason,
        expected_installation=(
            verdict.area.expected_installation if verdict.area else None
        ),
        address_id=address_id,
        fibre_distance_m=distance,
        fibre_reachable=reachable,
        checked_at=at or datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    # made by itself only when it must be built and the address is known
    if verdict.answer == CoverageAnswer.MUST_BE_BUILT and address_id is not None:
        ask_building(db, scope=scope, asked_by="system", check=row)
    return row


def ask_building(
    db: Session,
    *,
    scope: TenantScope,
    asked_by: str,
    check: CoverageCheck | None = None,
    area_id: UUID | None = None,
    address_id: UUID | None = None,
    notes: str | None = None,
    request_id: UUID | None = None,
) -> BuildingRequest:
    """One open request per area and address: asking again returns it."""
    if check is not None:
        area_id = area_id or check.area_id
        address_id = address_id or check.address_id
    if area_id is not None and address_id is not None:
        held = db.scalar(
            select(BuildingRequest).where(
                BuildingRequest.tenant_id == scope.tenant_id,
                BuildingRequest.area_id == area_id,
                BuildingRequest.address_id == address_id,
                BuildingRequest.status.in_(
                    (BuildingStatus.ASKED, BuildingStatus.APPROVED)
                ),
            )
        )
        if held is not None:
            return held
    row = BuildingRequest(
        id=request_id or uuid4(),
        tenant_id=scope.tenant_id,
        check_id=check.id if check else None,
        area_id=area_id,
        address_id=address_id,
        asked_by=asked_by,
        notes=notes,
    )
    db.add(row)
    db.flush()
    return row
