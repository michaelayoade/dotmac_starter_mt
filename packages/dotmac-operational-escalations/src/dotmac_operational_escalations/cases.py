"""What the telling needs to know of a case, said by the module that keeps it.
Nothing of its content: a number, who has it, and whose it is."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

#: A group as notices name one: the kind of record and its id.
Group = tuple[str, UUID]


@dataclass(frozen=True, slots=True)
class Case:
    number: str
    open: bool = True
    #: Who it is assigned to.
    people: tuple[UUID, ...] = ()
    #: Their team, told when nobody has it: persons, groups and roles.
    team_people: tuple[UUID, ...] = ()
    team: tuple[Group, ...] = ()
    team_roles: tuple[str, ...] = ()
    leaders: tuple[Group, ...] = ()
    #: Its notice is never held back by quiet hours.
    serious: bool = False


CaseReader = Callable[[Session, UUID, str], Case | None]
_READERS: Final[dict[str, CaseReader]] = {}


#: The subject types whose later levels stop once somebody has the case.
_STOPS: Final[set[str]] = set()


#: The subject types whose levels count every hour, not working hours only.
_ALWAYS: Final[set[str]] = set()


def install_cases(
    subject_type: str,
    reader: CaseReader,
    *,
    later_after_taken: bool = True,
    office_hours: bool = True,
) -> None:
    """Where a policy of this kind of case starts: whether later levels are told
    once somebody has it, and whether only working hours count."""
    _READERS[subject_type] = reader
    _STOPS.discard(subject_type)
    _ALWAYS.discard(subject_type)
    if not later_after_taken:
        _STOPS.add(subject_type)
    if not office_hours:
        _ALWAYS.add(subject_type)


def clock_of(subject_type: str, said: str | None) -> str:
    """ "always" or "working": the policy's answer, else its kind's start."""
    return said or ("always" if subject_type in _ALWAYS else "working")


def later_after_taken(subject_type: str, said: bool | None) -> bool:
    """The policy's answer, else where its kind of case starts."""
    return said if said is not None else subject_type not in _STOPS


def case_of(
    db: Session, tenant_id: UUID, subject_type: str, reference: str
) -> Case | None:
    """None: the case is gone. A kind nobody answers for has a number only, so
    that chosen levels are still told and an unchosen one says nobody."""
    reader = _READERS.get(subject_type)
    if reader is None:
        return Case(number=f"{subject_type} {reference[:8]}")
    return reader(db, tenant_id, reference)


__all__ = [
    "Case",
    "CaseReader",
    "Group",
    "case_of",
    "clock_of",
    "install_cases",
    "later_after_taken",
]
