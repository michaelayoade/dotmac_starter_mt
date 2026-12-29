"""The one place for the three distance checks.

An area's "at most km from the centre", the nearest fibre point and the nearest
street cabinet are all measured here. The points come from whoever owns the
network; this module holds none of them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from math import asin, cos, radians, sin, sqrt

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_qualification.settings import CABINET_REACH_M, FIBRE_REACH_M

Point = tuple[float, float]
#: An area is one or more pieces; a piece is a closed ring of points.
Border = Sequence[Sequence[Sequence[float]]]


def metres_between(a: Point, b: Point) -> float:
    lat_a, lon_a, lat_b, lon_b = map(radians, (*a, *b))
    part = sin((lat_b - lat_a) / 2) ** 2
    part += cos(lat_a) * cos(lat_b) * sin((lon_b - lon_a) / 2) ** 2
    return 2 * 6_371_000 * asin(sqrt(part))


def inside(point: Point, border: Border) -> bool:
    return any(_in_ring(point, ring) for ring in border)


def _in_ring(point: Point, ring: Sequence[Sequence[float]]) -> bool:
    lat, lon = point
    found = False
    for index, (lat_a, lon_a) in enumerate(ring):
        lat_b, lon_b = ring[index - 1]
        if (lat_a > lat) != (lat_b > lat):
            if lon < lon_a + (lat - lat_a) * (lon_b - lon_a) / (lat_b - lat_a):
                found = not found
    return found


def centre(border: Border) -> Point:
    """The middle of the area's furthest points, as today."""
    lats = [point[0] for ring in border for point in ring]
    lons = [point[1] for ring in border for point in ring]
    return (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2


def within_area_distance(point: Point, border: Border, km: Decimal) -> bool:
    return metres_between(point, centre(border)) <= float(km) * 1000


def nearest_m(point: Point, others: Iterable[Point]) -> float | None:
    return min((metres_between(point, other) for other in others), default=None)


def fibre_reach(
    db: Session, scope: TenantScope, point: Point, fibre_points: Iterable[Point]
) -> tuple[int | None, bool]:
    """Distance to the nearest fibre point, and whether that reaches."""
    found = nearest_m(point, fibre_points)
    limit = resolve(db, FIBRE_REACH_M, tenant_id=scope.tenant_id)
    if found is None:
        return None, False
    return round(found), found <= limit


def cabinet_answer(
    db: Session, scope: TenantScope, point: Point, cabinets: Iterable[Point]
) -> str:
    """ "yes", "no", or "unknown" when no cabinet is known."""
    found = nearest_m(point, cabinets)
    if found is None:
        return "unknown"
    limit = resolve(db, CABINET_REACH_M, tenant_id=scope.tenant_id)
    return "yes" if found <= limit else "no"
