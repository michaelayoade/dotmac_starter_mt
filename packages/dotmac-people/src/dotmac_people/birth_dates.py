"""A staff member's date of birth, entered by HR. It is the person's one date of
birth (Party's identity details), so that birthday messages find colleagues and
nobody keeps a second one. Nothing here says a year or an age to anybody who
lacks the right to private staff details.

People runs without Party, so the reading and the writing are asked of a point;
``party_people`` gives it where the two are composed."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_people.models import Employee

#: Who keeps a person's date of birth.
BIRTH_DATES: Final = "people.birth_dates"


@dataclass(frozen=True, slots=True)
class BirthDates:
    code: str
    #: ``(ctx, person_party, born)`` -> False where it can't be recorded by
    #: this person, inside the command of the press.
    record: Callable[[Any, UUID, date], bool]
    #: ``(db, tenant_id, person_parties, viewer)`` -> the dates this viewer may
    #: see.
    born: Callable[[Any, UUID, Sequence[UUID], Any], Mapping[UUID, date]]
    #: ``()`` -> the rights of other records that open a date.
    rights: Callable[[], set[str]]


def _keeper() -> BirthDates | None:
    try:
        given = active_contributions(BIRTH_DATES)
    except ContributionError:  # nothing composed: a test of the definition
        return None
    return next((one for one in given if isinstance(one, BirthDates)), None)


_REFUSED = T(
    "people.birth_date.refused",
    "The date of birth can't be recorded. It must be in the past. Where the "
    "person is also a customer or known otherwise, a super administrator records "
    "it, or somebody who holds the identity right of that record",
)


def _set(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    person = ctx.db.get(Employee, record_id)
    said = values.get("born")
    keeper = _keeper()
    if person is None or person.tenant_id != ctx.tenant_id or not said:
        raise ActionRefused(_REFUSED)
    if keeper is None:
        raise ActionRefused(_REFUSED)
    try:
        born = date.fromisoformat(said) if isinstance(said, str) else said
    except ValueError:
        raise ActionRefused(_REFUSED) from None
    if not keeper.record(ctx, person.party_id, born):
        raise ActionRefused(_REFUSED)


ACTION = action(
    "birth_date",
    T("people.action.birth_date", "Date of birth"),
    "people.private.change",
    _set,
    ask=(
        ActionField(
            "born", T("people.field.born", "Date of birth"), "date", required=True
        ),
    ),
    refusals=(_REFUSED,),
)


def _born(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    keeper = _keeper()
    if keeper is None:
        return {}
    rows = db.execute(
        sa.select(Employee.id, Employee.party_id).where(
            Employee.tenant_id == scope.tenant_id, Employee.id.in_(ids)
        )
    ).all()
    dates = keeper.born(db, scope.tenant_id, [row[1] for row in rows], viewer)
    return {
        row_id: dates[party].isoformat() for row_id, party in rows if party in dates
    }


def asks_rights() -> set[str]:
    """The identity rights of other records, so that whoever holds them is seen
    to hold them on the staff page."""
    keeper = _keeper()
    return set() if keeper is None else keeper.rights()


def _column() -> Any:
    made = computed(
        "born_on", "Date of birth", _born, label_id="people.employee.born_on"
    )
    return replace(
        made,
        column=replace(
            made.column,
            private=True,
            uses=Use.PAGE,
            permission="people.private.read",
        ),
    )


COLUMN = _column()
