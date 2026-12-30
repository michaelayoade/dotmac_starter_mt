"""Who is employed here: asked by what concerns employment (a loan, pay), which
is not the same as having a sign-in.

The kernel holds the question; the people module answers it by installing a
road. Where it runs, "employed" is a person with a running employment, with a
login or without. Where it does not, the company's staff by role
(``role_rights.current_staff``) are all there is to go by.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from dotmac_kernel.channels import person_addresses
from dotmac_kernel.contributions import ContributionError, loaded_modules
from dotmac_kernel.display import company_day
from dotmac_kernel.models import Party


@dataclass(frozen=True)
class EmploymentRoad:
    #: ``employed(db, tenant_id)``: a select of one column, the party id of every
    #: person of this company whose employment is running today. One row or
    #: several for a person: it is only asked "is this id among them".
    employed: Callable[[Session, UUID], Select[tuple[UUID]]]
    #: ``left(db, tenant_id, day)``: a select of one column, the party id of
    #: everybody whose last working day is before that day. Somebody never
    #: employed is not among them.
    left: Callable[[Session, UUID, date], Select[tuple[UUID]]] | None = None
    #: ``away(db, tenant_id, day)``: a select of one column, the party id of
    #: everybody who is off that whole day (approved leave) or suspended on it.
    away: Callable[[Session, UUID, date], Select[tuple[UUID]]] | None = None
    #: ``company_mail(db, tenant_id)``: the company's own mail domains, as
    #: said in the settings; empty where none is.
    company_mail: Callable[[Session, UUID], frozenset[str]] | None = None
    #: The module that answers; its road is not asked while it is switched off.
    module: str = "people"


_ROAD: list[EmploymentRoad] = []


def install_employment(road: EmploymentRoad) -> None:
    _ROAD[:] = [road]


def employment_road() -> EmploymentRoad | None:
    if not _ROAD:
        return None
    try:
        if not loaded_modules().has(_ROAD[0].module):
            return None
    except ContributionError:
        pass  # nothing composed (a command, a test): whoever installed it answers
    return _ROAD[0]


def has_left(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """Whether their last working day is past. Nobody has where nothing answers."""
    road = employment_road()
    if road is None or road.left is None:
        return False
    gone = road.left(db, tenant_id, company_day(db, tenant_id, datetime.now(UTC)))
    column = next(iter(gone.subquery().c))
    return db.scalar(select(column).where(column == party_id).limit(1)) is not None


def company_domains(db: Session, tenant_id: UUID) -> frozenset[str]:
    road = employment_road()
    if road is None or road.company_mail is None:
        return frozenset()
    return road.company_mail(db, tenant_id)


def company_address(db: Session, tenant_id: UUID, address: str) -> bool:
    """Of the company's mail domains; with none said, none is known to be."""
    domain = address.rpartition("@")[2].strip().lower()
    return any(
        domain == own or domain.endswith(f".{own}")
        for own in company_domains(db, tenant_id)
    )


def staff_address(db: Session, tenant_id: UUID, party_id: UUID, address: str) -> bool:
    """The address they signed in with here, or one of the company's: after
    somebody's last day it is the company's again."""
    person = db.get(Party, party_id)
    signs_in = "" if person is None else (person.email or "")
    return address.strip().lower() == signs_in.strip().lower() or company_address(
        db, tenant_id, address
    )


def no_own_address(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """Somebody who left, whose every e-mail address is the company's or the
    one they signed in with: no mail reaches them as a customer."""
    if not has_left(db, tenant_id, party_id):
        return False
    person = db.get(Party, party_id)
    held = [a.value for a in person_addresses(db, tenant_id, party_id, "email")]
    every = [a for a in (*held, "" if person is None else person.email) if a]
    return bool(every) and all(staff_address(db, tenant_id, party_id, a) for a in every)


__all__ = [
    "EmploymentRoad",
    "company_address",
    "company_domains",
    "employment_road",
    "has_left",
    "install_employment",
    "no_own_address",
    "staff_address",
]
