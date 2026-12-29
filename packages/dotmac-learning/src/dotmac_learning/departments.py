"""The departments an announcement may be for. Learning keeps none: whoever
keeps the staff offers them. Without one there is nothing to choose."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

#: A ``Partner`` whose target answers ``choices(db, tenant_id) -> [(id, name)]``,
#: ``members(db, tenant_id, department_ids) -> [person id]`` (who is in them
#: now) and ``theirs(person_id)``: a query of the department ids the person is
#: in, for the condition of a list. Only modules that are on.
DEPARTMENT_POINT: Final = "learning.departments"


def _keepers() -> tuple[Any, ...]:
    try:
        said: Any = active_contributions(DEPARTMENT_POINT)
    except ContributionError:
        return ()
    return tuple(one.target for one in said)


def choices(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    return [one for k in _keepers() for one in k.choices(db, tenant_id)]


def members(db: Session, tenant_id: UUID, ids: Collection[UUID]) -> tuple[UUID, ...]:
    if not ids:
        return ()
    found = (p for k in _keepers() for p in k.members(db, tenant_id, tuple(ids)))
    return tuple(dict.fromkeys(found))


def theirs(person_id: UUID) -> list[Any]:
    return [k.theirs(person_id) for k in _keepers()]


__all__ = ["DEPARTMENT_POINT", "choices", "members", "theirs"]
