"""Dates of each person, for whatever acts on them: a campaign, a staff notice.

A module (or the application) offers a ``PersonDate``; nothing here names one
but the birthday, which is party's own. ``Narrow`` chooses among people and
``Leave`` says who is left out unless somebody asks otherwise.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import falls_on
from sqlalchemy.orm import Session

from dotmac_party.models import Party, PartyIdentity

LEAP_FEB: Final = "feb28"


@dataclass(frozen=True, slots=True)
class PersonDate:
    code: str
    label: str
    #: ``(db, tenant_id, day, leap) -> {party: the date as it was}`` for those
    #: whose date falls on ``day``.
    on: Callable[[Session, UUID, date, str], dict[UUID, date]]
    #: Comes round every year; otherwise it happens once.
    yearly: bool = True
    #: Nobody choosing who to write to sees the date or who has it.
    private: bool = False


@dataclass(frozen=True, slots=True)
class Narrow:
    code: str
    options: Callable[[Session, UUID], Sequence[tuple[str, str]]]
    keep: Callable[[Session, UUID, Sequence[UUID], str], set[UUID]]


@dataclass(frozen=True, slots=True)
class Leave:
    code: str
    drop: Callable[[Session, UUID, Sequence[UUID]], set[UUID]]


DATES: dict[str, PersonDate] = {}
NARROWS: dict[str, Narrow] = {}
LEAVES: dict[str, Leave] = {}


def offer(*things: PersonDate | Narrow | Leave) -> None:
    for thing in things:
        if isinstance(thing, PersonDate):
            DATES[thing.code] = thing
        elif isinstance(thing, Narrow):
            NARROWS[thing.code] = thing
        else:
            LEAVES[thing.code] = thing


def event_day(today: date, days_after: int) -> date:
    """The date that falls due today for "so many days after it" (less than
    nought: before). As the automations' date rule counts."""
    return today - timedelta(days=days_after)


def _birthdays(db: Session, tenant_id: UUID, day: date, leap: str) -> dict[UUID, date]:
    rows = db.execute(
        sa.select(PartyIdentity.party_id, PartyIdentity.date_of_birth)
        .join(
            Party,
            sa.and_(
                Party.tenant_id == PartyIdentity.tenant_id,
                Party.id == PartyIdentity.party_id,
            ),
        )
        .where(
            PartyIdentity.tenant_id == tenant_id,
            Party.is_active.is_(True),
            falls_on(PartyIdentity.date_of_birth, day, leap),
        )
    )
    return dict(rows.tuples().all())


def _died(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    return set(
        db.scalars(
            sa.select(PartyIdentity.party_id).where(
                PartyIdentity.tenant_id == tenant_id,
                PartyIdentity.party_id.in_(ids),
                PartyIdentity.died_on.is_not(None),
            )
        )
    )


offer(
    PersonDate("birthday", "Birthday", _birthdays, private=True),
    Leave("died", _died),
)

__all__ = [
    "DATES",
    "LEAP_FEB",
    "LEAVES",
    "NARROWS",
    "Leave",
    "Narrow",
    "PersonDate",
    "event_day",
    "falls_on",
    "offer",
]
