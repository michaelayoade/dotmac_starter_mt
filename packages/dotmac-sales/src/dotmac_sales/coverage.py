"""Sales asks whether a place can be served; the network's owner answers.

A module that knows cabinets and ports contributes the kernel's ``Partner`` to
``sales.coverage``, without importing Sales. Its ``target`` has
``answer(db, tenant_id, place_id) -> (reachable, reason)``, where reachable is
"yes", "no" or "unknown", or ``None`` where it has no opinion (nothing is
recorded with it at all). Without such a module, or where none has an opinion,
the question is not asked.

Several owners may answer, and they go together here and nowhere else: a no that
somebody decided wins; otherwise any yes is yes; no only when every owner with an
opinion says no; otherwise it is unknown, to be checked by a person.

A target may also have
``answer_at(db, tenant_id, latitude, longitude) -> (reachable, reason)``, used
where somebody gave the point itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

__all__ = [
    "COVERAGE_POINT",
    "NO",
    "UNKNOWN",
    "YES",
    "CoverageAnswer",
    "ask",
]

COVERAGE_POINT: Final = "sales.coverage"
YES: Final = "yes"
NO: Final = "no"
UNKNOWN: Final = "unknown"
NOT_SAID: Final = "Coverage has not been checked"


@dataclass(frozen=True, slots=True)
class CoverageAnswer:
    reachable: str
    reason: str = ""
    #: Somebody decided it: no other owner's yes overrules it.
    final: bool = False


def _asked(
    db: Session,
    target: object,
    tenant_id: UUID,
    place_id: UUID,
    point: tuple[float, float] | None,
) -> CoverageAnswer | None:
    """One answerer. A fault is the kernel's to keep out: the point says
    that entry is left out and answers "unknown"."""
    at = getattr(target, "answer_at", None)
    if point is not None and at is not None:
        said = at(db, tenant_id, *point)
    else:
        said = target.answer(db, tenant_id, place_id)  # type: ignore[attr-defined]
    return None if said is None else CoverageAnswer(*said)


def ask(
    db: Session,
    tenant_id: UUID,
    place_id: UUID,
    point: tuple[float, float] | None = None,
) -> CoverageAnswer | None:
    """``None``: nobody has an opinion, so nothing is asked."""
    try:
        answerers = active_contributions(COVERAGE_POINT)
    except ContributionError:
        answerers = ()
    said = [_asked(db, item.target, tenant_id, place_id, point) for item in answerers]
    answers = [found for found in said if found is not None]
    if not answers:
        return None
    for found in answers:
        if found.reachable == NO and found.final:
            return found
    for found in answers:
        if found.reachable == YES:
            return found
    if all(found.reachable == NO for found in answers):
        return answers[0]
    return next(
        (found for found in answers if found.reachable == UNKNOWN),
        CoverageAnswer(UNKNOWN, NOT_SAID),
    )
