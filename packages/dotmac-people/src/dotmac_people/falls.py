"""What falls in somebody's approved leave or suspension: visits, tickets and
approvals, counted by the module that holds them. Shown on the request or the
suspension, and told once to whoever plans that sort. Nothing is moved."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.person_now import holders
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_people.leaving import AWAY_WORK, AwayWork
from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, LeaveStatus, Suspension

FALLS: Final = NoticeDeclaration(
    code="people.work_falls_in_absence",
    label="Work falls in somebody's absence",
    variables=("name", "what", "first", "last"),
    audiences=("planner",),
    outside=(),
    sample={
        "name": "A. Person",
        "what": "Visits: 3",
        "first": "3 March",
        "last": "7 March",
    },
)
TEXTS: Final = tuple(
    MessageText(
        FALLS.code,
        "Work falls in {name}'s absence",
        "{what} of {name} falls between {first} and {last}. Nothing is moved.",
        channel,
    )
    for channel in FALLS.channels
)

#: A suspension that runs until it is lifted.
_OPEN_END: Final = date(9998, 12, 31)


def falls_in(
    db: Session, tenant_id: UUID, person: UUID, first: date, last: date
) -> list[tuple[AwayWork, int]]:
    found = []
    for source in active_contributions(AWAY_WORK):
        if isinstance(source, AwayWork):
            number = source.count(db, tenant_id, person, first, last)
            if number:
                found.append((source, number))
    return found


def tell_planner(
    db: Session,
    employee: Employee,
    first: date,
    until: date | None,
    absence: str,
) -> None:
    """Once for each absence and sort: the key holds a second telling back."""
    last = until or _OPEN_END
    for source, number in falls_in(
        db, employee.tenant_id, employee.party_id, first, last
    ):
        planners = sorted(
            (
                one.id
                for one in holders(db, employee.tenant_id, source.right)
                if one.id != employee.party_id
            ),
            key=str,
        )
        if not planners:
            continue
        raise_notice(
            db,
            employee.tenant_id,
            FALLS.code,
            key=f"{FALLS.code}:{absence}:{source.code}",
            values={
                "name": employee.employee_name,
                "what": f"{source.label}: {number}",
                "first": f"{first:%-d %B}",
                # the words of any open absence: not who is suspended
                "last": "not known yet" if until is None else f"{until:%-d %B}",
            },
            audiences={"planner": planners},
            now=datetime.now(UTC),
        )


def _entries(
    ctx: ListContext, row: LeaveRequest | Suspension, last: date
) -> list[Entry]:
    employee = ctx.db.get(Employee, row.employee_id)
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    return [
        Entry(
            f"{row.id}:{source.code}",
            row.created_at,
            employee.employee_name,
            f"{source.label}: {number}",
        )
        for source, number in falls_in(
            ctx.db, ctx.tenant_id, employee.party_id, row.from_day, last
        )
    ]


def _may(ctx: ListContext, code: str) -> bool:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    party = ctx.db.get(Party, UUID(ctx.actor_id))
    if tenant is None or party is None:
        return False
    return authorize_party(ctx.db, tenant=tenant, party=party, code=code)


def leave_lines(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """For whoever decides the request: the one asked, or for anyone."""
    row = None if offset else ctx.db.get(LeaveRequest, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    if row.status not in (LeaveStatus.SUBMITTED, LeaveStatus.APPROVED):
        return []
    if row.asked_party_id != UUID(ctx.actor_id) and not _may(
        ctx, "people.leave.decide"
    ):
        return []
    return _entries(ctx, row, row.until_day)


def suspension_lines(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = None if offset else ctx.db.get(Suspension, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id or row.never_held:
        return []
    return _entries(ctx, row, row.until_day or _OPEN_END)


_LABEL: Final = T("people.section.falls_in", "In these days")
ON_LEAVE: Final = EntriesSection("falls_in", _LABEL, leave_lines)
ON_SUSPENSION: Final = EntriesSection("falls_in", _LABEL, suspension_lines)

__all__ = ["FALLS", "ON_LEAVE", "ON_SUSPENSION", "falls_in", "tell_planner"]
