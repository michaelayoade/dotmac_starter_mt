"""The picture of a staff person, beside their name.

The module that stores files installs how to keep and hand over a picture; who
declares a staff record says so with `staff_person`. Nothing installed, or the
company has it off: there is no picture, and names stand as before. Only signed
in staff are ever given one."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class PersonPictureRoad:
    #: Whether this company offers staff photos.
    offered: Callable[[Session, UUID], bool]
    #: ``versions(db, tenant_id, party_ids)``: who has a picture, and a mark that
    #: changes with each new one. Empty while the company has it off.
    versions: Callable[[Session, UUID, Sequence[UUID]], dict[UUID, str]]
    #: ``address(request, local, **params)``: a route of the module that keeps
    #: the pictures, or ``""`` where the app has none.
    address: Callable[..., str]
    #: ``end(db, tenant_id, party_id, actor)``: out of sight at once.
    end: Callable[[Session, UUID, UUID, UUID], None]


_ROAD: list[PersonPictureRoad] = []
_STAFF: dict[type, str] = {}


def install_person_picture(road: PersonPictureRoad) -> None:
    _ROAD[:] = [road]


def person_picture_road() -> PersonPictureRoad | None:
    return _ROAD[0] if _ROAD else None


def staff_person(model: type, party_column: str) -> None:
    """A record of ``model`` is a staff person; the column holds their party."""
    _STAFF[model] = party_column


def is_staff_person(model: type) -> bool:
    return model in _STAFF


def pictures_of(
    request: Any, db: Session, tenant_id: UUID, model: type, record_ids: Sequence[str]
) -> dict[str, tuple[str, UUID]]:
    """By record id, ``(picture address, party id)`` of those who have one. One
    question for all of them."""
    road = person_picture_road()
    column = _STAFF.get(model)
    if road is None or column is None or not record_ids:
        return {}
    if not road.offered(db, tenant_id):
        return {}
    table: Any = model
    try:
        keys = [UUID(str(one)) for one in record_ids]
    except ValueError:
        return {}
    parties = {
        str(row[0]): row[1]
        for row in db.execute(
            select(table.id, getattr(table, column)).where(
                table.tenant_id == tenant_id, table.id.in_(keys)
            )
        )
        if row[1] is not None
    }
    versions = road.versions(db, tenant_id, sorted(set(parties.values())))
    out: dict[str, tuple[str, UUID]] = {}
    for record_id, party in parties.items():
        if party not in versions:
            continue
        address = road.address(request, "staff_photo", party_id=party)
        if address:
            out[record_id] = (f"{address}?v={versions[party]}", party)
    return out


__all__ = [
    "PersonPictureRoad",
    "install_person_picture",
    "is_staff_person",
    "person_picture_road",
    "pictures_of",
    "staff_person",
]
