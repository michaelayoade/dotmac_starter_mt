"""What still stands on somebody who is leaving, and handing it over. Each sort
comes from the module that owns it, which hands one over by its own rule and
right. The list opens from the staff record; ticked rows are handed over at
once. Ending an employment says what is left and never waits for it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import party_held
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.contracts import AssignmentType
from dotmac_people.leaving import FINAL_PAY_ROADS, PAYROLL_HAS_SOMETHING
from dotmac_people.models import Employee, PositionAssignment
from dotmac_people.records import LeavingNotice
from dotmac_people.settings import TELL_HANDOVER

HANDOVER: Final = "people.handover"
LIST: Final = "people.handover"
#: Chosen instead of a colleague: nobody has it until it is planned again.
TO_PLANNER: Final = "planner"
RIGHT: Final = "people.employee.end"


@dataclass(frozen=True, slots=True)
class HandoverSource:
    """One sort of thing that stands on a person."""

    code: str
    label: str
    #: The owner's right to give one of these to somebody else.
    right: str
    #: ``(db, tenant_id, person_party)`` -> ``(key, words)`` for each.
    items: Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]]
    #: ``(ctx, key, from_party, to_party)``; raises ``ActionRefused`` in words.
    give: Callable[[ListContext, str, UUID, UUID], None]
    #: ``(ctx, key, from_party)``: back to whoever plans it, on nobody; ``None``
    #: where one of this sort must always be somebody's.
    back: Callable[[ListContext, str, UUID], None] | None = None


def _sources() -> list[HandoverSource]:
    return [s for s in active_contributions(HANDOVER) if isinstance(s, HandoverSource)]


def standing(
    db: Session, tenant_id: UUID, person: UUID
) -> list[tuple[HandoverSource, str, str]]:
    """``(source, key, words)`` of everything on this person."""
    return [
        (source, key, words)
        for source in _sources()
        for key, words in source.items(db, tenant_id, person)
    ]


def still_held(ctx: ListContext, record_id: str) -> list[tuple[T, str]]:
    """For the form that ends an employment: what is left, by sort."""
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    counts = Counter(
        source.label
        for source, _, _ in standing(ctx.db, ctx.tenant_id, employee.party_id)
    )
    lines = []
    if counts:
        said = ", ".join(f"{label}: {number}" for label, number in counts.items())
        lines.append((T("people.handover.left", "Still to hand over"), said))
    tied = _ties(ctx.db, ctx.tenant_id, [employee.party_id]).get(employee.party_id)
    if tied:
        said = ", ".join(f"{sort}: {number}" for sort, number in tied)
        lines.append((T("people.handover.tied", "Still open"), said))
    return lines


def said_at_the_change(ctx: ListContext, record_id: str) -> list[tuple[T, str]]:
    """For the form that moves or takes back an ending: who was already given
    their post to act in, and from when. It stays as it was given."""
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    held = select(PositionAssignment.position_id).where(
        PositionAssignment.tenant_id == ctx.tenant_id,
        PositionAssignment.employee_id == employee.id,
    )
    rows = ctx.db.execute(
        select(Party.display_name, PositionAssignment.start_date)
        .join(Employee, Employee.party_id == Party.id)
        .join(PositionAssignment, PositionAssignment.employee_id == Employee.id)
        .where(
            PositionAssignment.tenant_id == ctx.tenant_id,
            PositionAssignment.position_id.in_(held),
            PositionAssignment.employee_id != employee.id,
            PositionAssignment.assignment_type == AssignmentType.ACTING,
            PositionAssignment.end_date.is_(None),
        )
    ).all()
    return (
        [
            (T("people.handover.acting", "Acting in their post"), f"{name}, from {day}")
            for name, day in rows
        ]
        + [
            (
                # the heading says nothing about pay where the line doesn't
                T("people.handover.payroll", "Payroll")
                if line == PAYROLL_HAS_SOMETHING
                else T("people.handover.pay", "Pay already worked out"),
                line,
            )
            for road in active_contributions(FINAL_PAY_ROADS)
            if road.stale is not None
            for line in road.stale(ctx, employee.party_id)
        ]
        + still_held(ctx, record_id)
    )


def _leavers(ctx: ListContext, only: str) -> list[Employee]:
    query = select(Employee).where(Employee.tenant_id == ctx.tenant_id)
    if only:
        try:
            query = query.where(Employee.id == UUID(only))
        except ValueError:
            return []
    else:
        noticed = select(LeavingNotice.employee_id).where(
            LeavingNotice.tenant_id == ctx.tenant_id,
            LeavingNotice.withdrawn_on.is_(None),
            LeavingNotice.taken_on.is_(None),
        )
        query = query.where(
            Employee.date_of_leaving.is_not(None) | Employee.id.in_(noticed)
        )
    return list(ctx.db.scalars(query))


def _rows(ctx: ListContext, only: str) -> list[dict[str, Any]]:
    staff = _leavers(ctx, only)
    names = dict(
        ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id,
                Party.id.in_({e.party_id for e in staff}),
            )
        ).all()
    )
    found: list[dict[str, Any]] = []
    ties = _ties(ctx.db, ctx.tenant_id, [e.party_id for e in staff])
    for employee in staff:
        unread: Counter[tuple[str, str]] = Counter()
        for source, key, words in standing(ctx.db, ctx.tenant_id, employee.party_id):
            if not ctx.can(source.right):
                unread[source.code, source.label] += 1
                continue
            found.append(
                {
                    "id": f"{employee.id}:{source.code}:{key}",
                    "person": names.get(employee.party_id, ""),
                    "sort": source.label,
                    "what": words,
                }
            )
        # who may end an employment need not read what it leaves behind
        found.extend(
            {
                "id": f"{employee.id}:{code}:",
                "person": names.get(employee.party_id, ""),
                "sort": label,
                "what": str(number),
            }
            for (code, label), number in unread.items()
        )
        # settled where each is kept; the count only, as above
        found.extend(
            {
                "id": f"{employee.id}:{_TIE}:{sort}",
                "person": names.get(employee.party_id, ""),
                "sort": sort.capitalize(),
                "what": str(number),
            }
            for sort, number in ties.get(employee.party_id, ())
        )
    return found


def _parts(record_id: str) -> tuple[str, str, str]:
    employee, _, rest = record_id.partition(":")
    code, _, key = rest.partition(":")
    return employee, code, key


class _Reader:
    @property
    def permissions(self) -> frozenset[str]:
        """Each sort's own right is asked too, so the page's context knows it."""
        theirs = rights_where_installed("ticketing.work", "ticketing.administer")
        return frozenset({RIGHT, *(s.right for s in _sources()), *theirs()})

    def _all(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        if not ctx.can(RIGHT):
            return []
        rows = _rows(ctx, query.filter_value("employee") or "")
        needle = (query.search or "").strip().casefold()
        return [
            row
            for row in rows
            if not needle
            or any(needle in row[k].casefold() for k in ("person", "sort", "what"))
        ]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        def value(row: Mapping[str, Any], key: str) -> str:
            return str(row.get(key, "")).casefold()

        page, _meta = query.page_of(self._all(ctx, query), value)
        return page

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx, query))

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        if not ctx.can(RIGHT):
            return {}
        wanted = set(ids)
        return {
            row["id"]: row
            for employee in {_parts(i)[0] for i in wanted}
            if employee
            for row in _rows(ctx, employee)
            if row["id"] in wanted
        }

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> list[str]:
        return sorted(row["id"] for row in self._all(ctx, query))[:limit]

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> list[dict[str, Any]]:
        return self._all(ctx, query)[:limit]


def _version(ctx: ListContext, record_id: str) -> str | None:
    found = _Reader().records(ctx, [record_id]).get(record_id)
    return None if found is None else str(found["what"])


_NOT_THERE: Final = T("people.handover.gone", "This is not theirs any more")
_NO_RIGHT: Final = T("people.handover.right", "You may not hand this sort over")
_SAME: Final = T("people.handover.same", "Choose somebody else")
#: The only sorts shown: a sort not named here, a private one among them, stays
#: away by itself.
_SHOWN: Final = frozenset(
    {
        "expense claim",
        "money owed on a claim",
        "cash advance",
        "company card",
        "card line to explain",
        "vehicle booking",
    }
)
_TIE: Final = "tie"


def _ties(
    db: Session, tenant_id: UUID, people: Sequence[UUID]
) -> dict[UUID, list[tuple[str, int]]]:
    """What else the modules say still holds each of them: shown, never stops."""
    return {
        person: [(n, c) for n, c in sorts if n in _SHOWN]
        for person, sorts in party_held.tied(
            db, tenant_id=tenant_id, party_ids=people
        ).items()
    }


_SETTLE: Final = T(
    "people.handover.settle", "Not handed over: settle it where it is kept"
)
#: What the sources refuse with; a word the list doesn't declare is not shown.
NAMED_THERE: Final = T(
    "people.handover.process", "Change it on the approval process page"
)
NOT_BACK: Final = T("people.handover.back", "Give this one to a colleague")
OWN_LEAVE: Final = T("people.handover.own", "Nobody decides their own leave")
NO_POST: Final = T("people.handover.post", "This person cannot take the post")
NO_DAY: Final = T(
    "people.handover.day", "Say the last day first: notice, or end employment"
)


def _hand_over(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    employee_id, code, key = _parts(record_id)
    if record_id not in _Reader().records(ctx, [record_id]):
        raise ActionRefused(_NOT_THERE)
    if code == _TIE:
        raise ActionRefused(_SETTLE)
    employee = ctx.db.get(Employee, UUID(employee_id))
    source = next((s for s in _sources() if s.code == code), None)
    if employee is None or source is None:
        raise ActionRefused(_NOT_THERE)
    if not ctx.can(source.right):
        raise ActionRefused(_NO_RIGHT)
    if str(values["to"]) == TO_PLANNER:
        if source.back is None:
            raise ActionRefused(NOT_BACK)
        source.back(ctx, key, employee.party_id)
        return
    to = UUID(str(values["to"]))
    if to == employee.party_id:
        raise ActionRefused(_SAME)
    source.give(ctx, key, employee.party_id, to)
    _tell_taker(ctx, record_id, to, source.label, employee.employee_name)


def _tell_taker(
    ctx: ListContext, record_id: str, to: UUID, sort: str, leaver: str
) -> None:
    """The sort and whose it was, never its words. No address: no message."""
    if not resolve(ctx.db, TELL_HANDOVER, tenant_id=ctx.tenant_id):
        return
    address = ctx.db.scalar(
        select(Party.email).where(Party.tenant_id == ctx.tenant_id, Party.id == to)
    )
    if not address:
        return
    create_dispatch(
        ctx.db,
        ctx.tenant_id,
        idempotency_key=f"handover:{record_id}:{to}:{ctx.key}",
        on_conflict="return_existing",
        channel="email",
        category="leave",
        address=address,
        subject=f"Handed to you: {sort}",
        text=f"{sort} of {leaver} is now yours.\n",
        template_provenance="people:handover",
    )


def _colleagues(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Party.id, Party.display_name)
        .join(Employee, Employee.party_id == Party.id)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Employee.tenant_id == ctx.tenant_id,
            Employee.date_of_leaving.is_(None),
            Party.is_active.is_(True),
        )
        .order_by(Party.display_name)
        .limit(500)
    ).all()
    back = (
        [(TO_PLANNER, "Back to the planner, nobody yet")]
        if any(s.back and ctx.can(s.right) for s in _sources())
        else []
    )
    return back + [(str(key), name) for key, name in rows]


def _column(key: str, label: str) -> ColumnSpec:
    return ColumnSpec(
        key, T(f"people.col.{key}", label), True, kind="text", sortable=True
    )


HANDOVER_CATALOGUE = ColumnCatalogueSpec(
    LIST,
    (
        _column("person", "Leaving"),
        _column("sort", "Sort"),
        _column("what", "What"),
    ),
    default_sort="person",
    default_direction="asc",
    page_size=50,
    page_sizes=(25, 50, 100),
)

HANDOVER_LIST = ListSpec(
    code=LIST,
    title=T("people.list.handover", "To hand over"),
    route="people_handover",
    read=RIGHT,
    columns=LIST,
    reader=_Reader(),
    version=VersionSpec(of=lambda row: str(row["what"]), read=_version),
    filters=(
        FilterSpec(
            "employee",
            T("people.filter.employee", "Staff member"),
            record="employee",
        ),
    ),
    actions=(
        ActionSpec(
            "hand_over",
            T("people.action.hand_over", "Hand over to"),
            RIGHT,
            _hand_over,
            confirm=T(
                "people.action.hand_over.effect",
                "They go to your choice. Sent back to the planner, nobody has them.",
            ),
            fields=(
                ActionField(
                    "to",
                    T("people.field.hand_to", "To"),
                    "select",
                    required=True,
                    options=_colleagues,
                ),
            ),
            bulk=True,
            refusals=(
                _NOT_THERE,
                _NO_RIGHT,
                _SAME,
                OWN_LEAVE,
                NO_POST,
                NO_DAY,
                NAMED_THERE,
                NOT_BACK,
                _SETTLE,
            ),
            how=ActionKind.CHANGE,
        ),
    ),
)

HANDOVER_RELATION = RelationSpec(
    key="handover",
    label=T("people.relation.handover", "To hand over"),
    of="employee",
    list_code=LIST,
    filter="employee",
    columns=("sort", "what"),
)

__all__ = [
    "HANDOVER",
    "HANDOVER_CATALOGUE",
    "HANDOVER_LIST",
    "HANDOVER_RELATION",
    "NAMED_THERE",
    "NOT_BACK",
    "NO_DAY",
    "NO_POST",
    "OWN_LEAVE",
    "TO_PLANNER",
    "HandoverSource",
    "standing",
    "still_held",
]
