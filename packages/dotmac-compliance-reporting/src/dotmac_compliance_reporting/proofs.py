"""What shows that a duty was done, and who a person's manager is.

Both are lists another module may add to: the program never imports it here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


DONE: Final = "done"
NOT_DONE: Final = "not_done"
CANT_TELL: Final = "cant_tell"
PROOF_POINT: Final = "compliance_reporting.proofs"
MANAGER_POINT: Final = "compliance_reporting.managers"


@dataclass(frozen=True, slots=True)
class ProofSource:
    """``check(db, tenant_id, duty_id, period_start, period_end)`` answers
    ``done``, ``not_done`` or ``cant_tell``. Another module hands one over as a
    kernel ``Partner``: its code, and an object with ``label`` and ``check``."""

    code: str
    label: str
    check: Callable[[Session, UUID, UUID, date, date], str]


@dataclass(frozen=True, slots=True)
class ManagerSource:
    """``manager(db, tenant_id, person_id)``: that person's manager, or None."""

    code: str
    manager: Callable[[Session, UUID, UUID], UUID | None]


def _added(point: str) -> tuple[object, ...]:
    try:
        return active_contributions(point)
    except ContributionError:
        return ()


def proofs() -> tuple[ProofSource, ...]:
    added = tuple(_source(e) for e in _added(PROOF_POINT) if isinstance(e, Partner))
    return added


def _source(entry: Partner) -> ProofSource:
    held: Any = entry.target
    return ProofSource(entry.code, held.label, held.check)


def manager_of(db: Session, tenant_id: UUID, person_id: UUID) -> UUID | None:
    for source in _added(MANAGER_POINT):
        if isinstance(source, ManagerSource):
            found = source.manager(db, tenant_id, person_id)
            if found is not None:
                return found
    return None
