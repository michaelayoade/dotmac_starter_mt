"""Whether an address can be served, answered to whoever sells.

A place or a point is judged by the areas recorded here. Yes and no come from
an area; anything the areas don't tell is "unknown", never no. Staff are given
the reason; the others only the word.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.places import Place
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_qualification import coverage, reach, settings
from dotmac_qualification.models import CoverageAnswer, CoverageArea, CoverageReason

#: Where the masts and access points stand. Each entry's target is
#: ``(db, tenant_id, kinds) -> list[(latitude, longitude)]``.
MASTS: Final = "qualification.masts"
_WHY: Final = {
    CoverageReason.NO_COVERAGE: "Nothing is recorded for this place",
    CoverageReason.NOT_SOLD_HERE: "We do not sell here",
    CoverageReason.NOT_BUILT_YET: "The network is not built here",
    CoverageReason.TECHNOLOGY: "That kind of service is not possible here",
    CoverageReason.NO_CAPACITY: "There is no room for more customers here",
    CoverageReason.TOO_FAR: "Too far from the network",
}
_KINDS_ONLY: Final = "Only some kinds of service are sold here"
_NO_MAST: Final = "No mast or access point is known near enough"
_NO_POINT: Final = "The place has no point to measure from"


def _chain(db: Session, tenant_id: UUID, place_id: UUID) -> list[UUID]:
    """The place and those it lies in."""
    found: list[UUID] = []
    held: UUID | None = place_id
    while held is not None and held not in found:
        found.append(held)
        held = db.scalar(
            select(Place.parent).where(Place.tenant_id == tenant_id, Place.id == held)
        )
    return found


def _mast_limit(db: Session, tenant_id: UUID) -> int:
    scope = TenantScope(tenant_id)
    return int(resolve(db, settings.MAST_REACH_M, tenant_id=scope.tenant_id))


def _mast_near(db: Session, tenant_id: UUID, point: reach.Point) -> bool:
    scope = TenantScope(tenant_id)
    limit = _mast_limit(db, tenant_id)
    if not limit:
        return True  # not asked
    said = str(resolve(db, settings.MAST_KINDS, tenant_id=scope.tenant_id))
    kinds = [word.strip().lower() for word in said.split(",") if word.strip()]
    try:
        entries = active_contributions(MASTS)
    except ContributionError:
        return False
    masts = [
        one
        for entry in entries
        for one in entry.target(db, tenant_id, kinds)  # type: ignore[attr-defined]
    ]
    nearest = reach.nearest_m(point, masts)
    return nearest is not None and nearest <= limit


def answer_for(
    db: Session,
    tenant_id: UUID,
    point: reach.Point | None,
    place_id: UUID | None = None,
    *,
    technology: str | None = None,
) -> tuple[str, str]:
    """``(yes | no | unknown, why)``."""
    areas = list(
        db.scalars(select(CoverageArea).where(CoverageArea.tenant_id == tenant_id))
    )
    places = frozenset(_chain(db, tenant_id, place_id) if place_id else ())
    verdict = coverage.judge(
        areas,
        point,
        technology=technology,
        places=places,
    )
    why = _WHY.get(verdict.reason, "") if verdict.reason else ""
    if verdict.answer == CoverageAnswer.NO:
        return "no", why
    if verdict.answer != CoverageAnswer.YES:
        if point is None and verdict.reason is None:
            why = _NO_POINT
        return "unknown", why
    if technology is None and verdict.area is not None and verdict.area.technologies:
        return "unknown", _KINDS_ONLY
    if point is None:
        if _mast_limit(db, tenant_id):
            return "unknown", _NO_POINT
    elif not _mast_near(db, tenant_id, point):
        return "unknown", _NO_MAST
    return "yes", ""


def _for_sales(said: tuple[str, str]) -> tuple[str, str] | tuple[str, str, bool]:
    """A third word where somebody decided we do not sell there."""
    if said == ("no", _WHY[CoverageReason.NOT_SOLD_HERE]):
        return (*said, True)
    return said


def _in_use(db: Session, tenant_id: UUID) -> bool:
    return bool(
        db.scalar(
            select(CoverageArea.id)
            .where(CoverageArea.tenant_id == tenant_id, CoverageArea.is_active)
            .limit(1)
        )
    )


class ForSales:
    """``sales.coverage``: a recorded place."""

    def answer(
        self, db: Session, tenant_id: UUID, place_id: UUID
    ) -> tuple[Any, ...] | None:
        """``None``: no area is in use here, so this owner has no opinion."""
        if not _in_use(db, tenant_id):
            return None
        said = db.scalar(
            select(Place.position).where(
                Place.tenant_id == tenant_id, Place.id == place_id
            )
        )
        point = None
        if said:
            latitude, longitude = said.split(",")
            point = (float(latitude), float(longitude))
        return _for_sales(answer_for(db, tenant_id, point, place_id))

    def answer_at(
        self, db: Session, tenant_id: UUID, latitude: Any, longitude: Any
    ) -> tuple[Any, ...] | None:
        """For a point somebody gave; no area in use: no opinion."""
        if not _in_use(db, tenant_id):
            return None
        return _for_sales(
            answer_for(db, tenant_id, (float(latitude), float(longitude)))
        )


class ForCustomers:
    """``customers.coverage``: a point, and only the word."""

    def answer(self, db: Session, scope: Any, latitude: Any, longitude: Any) -> str:
        point = (float(latitude), float(longitude))
        return answer_for(db, scope.tenant_id, point)[0]


__all__ = ["MASTS", "ForCustomers", "ForSales", "answer_for"]
