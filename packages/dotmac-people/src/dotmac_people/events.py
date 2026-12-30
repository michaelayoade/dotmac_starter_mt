"""Company events: who is invited, their yes or no, a reminder, and the line in
the company calendar."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.models import Department, Employee
from dotmac_people.records import CompanyEvent, EventInvitation
from dotmac_people.settings import EVENT_REMINDER_DAYS
from dotmac_people.staff_dates import days_said
from dotmac_people.staff_forms import _named, _staff
from dotmac_people.still_here import still_employed


def _declared(code: str, label: str) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"people.{code}",
        label=label,
        variables=("name", "day", "what"),
        audiences=("person",),
        outside=(),
        sample={"name": "A. Person", "day": "3 March", "what": "Made up"},
    )


INVITED: Final = _declared("event_invited", "Invitation to a company event")
REMINDER: Final = _declared("event_reminder", "Company event coming up")
CALLED_OFF: Final = _declared("event_called_off", "Company event called off")
TEXTS: Final = (
    MessageText(
        INVITED.code,
        "Invitation: {what}",
        "{name}, you are invited to {what} on {day}.",
    ),
    MessageText(REMINDER.code, "Coming up: {what}", "{name}, {what} is on {day}."),
    MessageText(
        CALLED_OFF.code, "Called off: {what}", "{what} on {day} is called off."
    ),
)

NOTICES: Final = (INVITED, REMINDER, CALLED_OFF)


def _tell(
    db: Session,
    notice: NoticeDeclaration,
    invitation: Any,
    person: Any,
    key: str,
    now: datetime,
) -> None:
    raise_notice(
        db,
        invitation.tenant_id,
        notice.code,
        key=f"{notice.code}:{invitation.id}:{key}",
        values={
            "name": person.employee_name,
            "day": f"{invitation.on_day:%-d %B}",
            "what": invitation.title,
        },
        audiences={"person": [person.party_id]},
        now=now,
    )


def invite(ctx: ListContext, event_id: UUID, *wanted: Any) -> int:
    """Everybody on the staff who matches and isn't invited already."""
    event = ctx.db.get(CompanyEvent, event_id, with_for_update=True)
    if event is None or event.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such event.", code="blocked")
    if event.status != "planned" or event.on_day < company_day(
        ctx.db, ctx.tenant_id, ctx.now
    ):
        raise ConflictError("This event is over or called off.", code="blocked")
    already = set(
        ctx.db.scalars(
            select(EventInvitation.employee_id).where(
                EventInvitation.tenant_id == ctx.tenant_id,
                EventInvitation.event_id == event.id,
            )
        )
    )
    people = ctx.db.scalars(
        select(Employee).where(
            Employee.tenant_id == ctx.tenant_id,
            # nobody is invited to what comes after their last day
            still_employed(event.on_day),
            *wanted,
        )
    ).all()
    made = 0
    for person in people:
        if person.id in already:
            continue
        row = EventInvitation(
            tenant_id=ctx.tenant_id,
            event_id=event.id,
            employee_id=person.id,
            title=event.title,
            on_day=event.on_day,
            time_of_day=event.time_of_day,
            venue=event.venue,
            status="invited",
            called_off=False,
        )
        ctx.db.add(row)
        ctx.db.flush()
        _tell(ctx.db, INVITED, row, person, "first", ctx.now)
        made += 1
    return made


def _invite_person(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    invite(ctx, UUID(str(record_id)), Employee.id == UUID(str(values["invitee"])))


def _invite_department(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    invite(
        ctx,
        UUID(str(record_id)),
        Employee.department_id == UUID(str(values["department"])),
    )


ACTIONS: Final = (
    action(
        "invite_person",
        T("people.action.invite_person", "Invite a person"),
        "people.company_event.change",
        _invite_person,
        ask=(
            ActionField(
                "invitee",
                T("people.field.invitee", "Staff member"),
                "select",
                required=True,
                options=_staff,
            ),
        ),
    ),
    action(
        "invite_department",
        T("people.action.invite_department", "Invite a department"),
        "people.company_event.change",
        _invite_department,
        ask=(
            ActionField(
                "department",
                T("people.field.department", "Department"),
                "select",
                required=True,
                options=_named(Department),
            ),
        ),
    ),
)


def answer_blocked(db: Session, invitation: Any, actor: UUID, today: date) -> str:
    """Why this answer is not taken; empty: it is."""
    mine = work.staff_of(db, invitation.tenant_id, actor)
    if mine is None or mine.id != invitation.employee_id:
        return "Only the person invited answers."
    if invitation.called_off:
        return "The event was called off."
    if invitation.on_day < today:
        return "The event is over."
    return ""


def _reply_days(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict:
    """The last day to say yes or no, while an invitation is unanswered and
    `answer_blocked` would still take the answer."""
    open_ = db.scalars(
        select(EventInvitation).where(
            EventInvitation.tenant_id == scope.tenant_id,
            EventInvitation.id.in_(ids),
            EventInvitation.status == "invited",
            EventInvitation.called_off.is_(False),
            EventInvitation.on_day
            >= company_day(db, scope.tenant_id, datetime.now(UTC)),
        )
    )
    return {one.id: one.on_day for one in open_}


REPLY_BY: Final = computed(
    "reply_by",
    "Reply by",
    _reply_days,
    type=ColumnType.DATE,
    uses=Use.PAGE | Use.PICK,
)


def _invitations(
    db: Session, tenant_id: UUID, on: date, *wanted: Any
) -> list[tuple[Any, Any]]:
    rows = db.execute(
        select(EventInvitation, Employee)
        .join(
            Employee,
            (Employee.tenant_id == EventInvitation.tenant_id)
            & (Employee.id == EventInvitation.employee_id),
        )
        .where(
            EventInvitation.tenant_id == tenant_id,
            EventInvitation.called_off.is_(False),
            still_employed(on),
            *wanted,
        )
    )
    return [(row[0], row[1]) for row in rows]


def call_off(db: Session, event: Any, now: datetime) -> None:
    """Said on each invitation; who had not said no is told."""
    for invitation, person in _invitations(
        db,
        event.tenant_id,
        company_day(db, event.tenant_id, now),
        EventInvitation.event_id == event.id,
    ):
        invitation.called_off = True
        if invitation.status != "no" and invitation.on_day >= company_day(
            db, event.tenant_id, now
        ):
            _tell(db, CALLED_OFF, invitation, person, "once", now)
    db.flush()


def remind(db: Session, tenant_id: UUID, now: datetime) -> None:
    """So many days before, to who is coming or has not answered."""
    said = str(resolve(db, EVENT_REMINDER_DAYS, tenant_id=tenant_id) or "")
    for before in days_said(said):
        day = company_day(db, tenant_id, now) + timedelta(days=before)
        for invitation, person in _invitations(
            db,
            tenant_id,
            day,
            EventInvitation.on_day == day,
            EventInvitation.status != "no",
        ):
            _tell(db, REMINDER, invitation, person, f"{day}:{before}", now)


class _Events:
    label = "Company events"
    right = "people.company_event.read"

    def days(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[date, str]]:
        rows = db.execute(
            select(CompanyEvent.on_day, CompanyEvent.title)
            .where(
                CompanyEvent.tenant_id == tenant_id,
                CompanyEvent.status == "planned",
                CompanyEvent.on_day >= first,
                CompanyEvent.on_day <= last,
            )
            .order_by(CompanyEvent.on_day)
            .limit(200)
        )
        return [(row.on_day, row.title) for row in rows]


CALENDAR_EVENTS: Final = Partner("people.events", _Events())
