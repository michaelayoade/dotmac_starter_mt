"""Where whoever keeps skills hears that a course earned one.

Learning offers it, with date and proof; the keeper holds it as a proposal that
somebody confirms. Learning writes no record of the keeper's."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

#: A ``Partner`` whose target answers, idempotently on ``proof``:
#: ``choices(db, tenant_id) -> [(skill id, name)]``,
#: ``earned(db, tenant_id, person_id, skill_id, proof, course, on) -> None``
#: (``proof``: the completion's id; ``course``: its title; ``on``: the date),
#: ``withdrawn(db, tenant_id, proof) -> None``. Only modules that are on.
SKILL_POINT: Final = "learning.skill_earned"


def keepers() -> tuple[Any, ...]:
    try:
        said: Any = active_contributions(SKILL_POINT)
    except ContributionError:
        return ()
    return tuple(one.target for one in said)


def choices(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [
        (str(i), name)
        for keeper in keepers()
        for i, name in keeper.choices(db, tenant_id)
    ]


__all__ = ["SKILL_POINT", "choices", "keepers"]
