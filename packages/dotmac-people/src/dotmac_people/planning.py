"""What the dated changes, shifts, proposals and cases do when their actions run,
and what the daily job does."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import ColumnType, Use, Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.record_actions import Step
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session, object_session

from dotmac_people import competencies, events, work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.employed import away, left
from dotmac_people.employed import away as days_away
from dotmac_people.leaving import ROTA_ROADS
from dotmac_people.models import Employee
from dotmac_people.own_work import note_own, second_person
from dotmac_people.records import (
    AbsenceProposal,
    AttendanceDay,
    Attended,
    CompanyEvent,
    DisciplineCase,
    EventInvitation,
    HandbookAcknowledgement,
    HandbookDocument,
    HourRate,
    JobDescription,
    LeaveRequest,
    LeaveStatus,
    NotedBy,
    RotaShift,
    RotaSwap,
    StaffChange,
)
from dotmac_people.settings import CASE_ANSWER_DAYS, PROPOSE_ABSENCES
from dotmac_people.staff_dates import CASE_TO_ANSWER, DECISION_WITHDRAWN


def rate_for(
    db: Session, tenant_id: UUID, party_id: UUID, on: date
) -> tuple[Decimal, str] | None:
    """What an hour of this person's work costs on a day: their job title's
    rate, else their grade's. None: no rate is set."""
    employee = work.staff_of(db, tenant_id, party_id)
    if employee is None:
        return None
    for column, held in (
        (HourRate.designation_id, employee.designation_id),
        (HourRate.grade_id, employee.grade_id),
    ):
        if held is None:
            continue
        found = db.scalar(
            select(HourRate)
            .where(
                HourRate.tenant_id == tenant_id,
                column == held,
                HourRate.from_day <= on,
            )
            .order_by(HourRate.from_day.desc())
            .limit(1)
        )
        if found is not None:
            return found.rate, found.currency_code
    return None


def _source(shift_id: UUID) -> str:
    return f"people.rota:{shift_id}"


def _refused(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _not_one_of(db: Session, tenant_id: UUID, actor: UUID, *employees: UUID) -> None:
    mine = work.staff_of(db, tenant_id, actor)
    if mine is None or mine.id not in employees:
        return
    if second_person(db, tenant_id):
        raise _refused("Somebody else decides what is about you.")
    note_own(db, tenant_id, actor, "employee", mine.id)


def swap_about_me(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    """Shift swaps the person gives or takes: somebody else decides them."""
    if not second_person(db, tenant_id):
        return sa.false()
    mine = work.staff_of(db, tenant_id, person_id)
    if mine is None:
        return false()
    return (RotaSwap.to_employee_id == mine.id) | RotaSwap.shift_id.in_(
        select(RotaShift.id).where(
            RotaShift.tenant_id == tenant_id, RotaShift.employee_id == mine.id
        )
    )


def _employee(db: Session, tenant_id: UUID, employee_id: UUID) -> Employee:
    found = db.get(Employee, employee_id)
    if found is None or found.tenant_id != tenant_id:
        raise _refused("This person is not on the staff.")
    return found


def apply_change(db: Session, change: Any) -> None:
    """The fields named move onto the staff member."""
    employee = _employee(db, change.tenant_id, change.employee_id)
    for name in ("department_id", "designation_id", "grade_id"):
        if (value := getattr(change, name)) is not None:
            setattr(employee, name, value)
    db.flush()


def publish_shift(db: Session, shift: Any) -> None:
    person = _employee(db, shift.tenant_id, shift.employee_id).party_id
    for road in active_contributions(ROTA_ROADS):
        road.planned(  # type: ignore[attr-defined]
            db,
            shift.tenant_id,
            person,
            shift.starts_at,
            shift.ends_at,
            _source(shift.id),
        )


def drop_shift(db: Session, shift: Any) -> None:
    for road in active_contributions(ROTA_ROADS):
        road.dropped(db, shift.tenant_id, _source(shift.id))  # type: ignore[attr-defined]


def acknowledge(
    db: Session, *, tenant_id: UUID, actor: UUID, document_id: UUID, now: datetime
) -> None:
    """The signed-in person says they have read one published edition."""
    mine = work.staff_of(db, tenant_id, actor)
    document = db.get(HandbookDocument, document_id)
    if (
        mine is None
        or document is None
        or document.tenant_id != tenant_id
        or document.status != "published"
    ):
        raise _refused("There is nothing to read here.")
    if db.scalar(
        select(HandbookAcknowledgement.id).where(
            HandbookAcknowledgement.tenant_id == tenant_id,
            HandbookAcknowledgement.document_id == document_id,
            HandbookAcknowledgement.employee_id == mine.id,
        )
    ):
        return
    db.add(
        HandbookAcknowledgement(
            tenant_id=tenant_id,
            document_id=document_id,
            employee_id=mine.id,
            read_at=now,
        )
    )
    db.flush()


def apply_due(db: Session, *, tenant_id: UUID, on: date) -> int:
    """Planned changes whose day has come. Run inside the job."""
    due = db.scalars(
        select(StaffChange).where(
            StaffChange.tenant_id == tenant_id,
            StaffChange.status == "planned",
            StaffChange.from_day <= on,
        )
    ).all()
    for change in due:
        apply_change(db, change)
        change.status = "applied"
    db.flush()
    return len(due)


def propose_absences(db: Session, *, tenant_id: UUID, on: date) -> int:
    """Yesterday, where it was a working day: everybody at work then with no
    attendance and no leave is proposed absent. Nothing is noted."""
    if not resolve(db, PROPOSE_ABSENCES, tenant_id=tenant_id):
        return 0
    day = on - timedelta(days=1)
    if day not in work.working_days(db, tenant_id, day, day):
        return 0
    noted = select(AttendanceDay.employee_id).where(
        AttendanceDay.tenant_id == tenant_id, AttendanceDay.on_day == day
    )
    away = select(LeaveRequest.employee_id).where(
        LeaveRequest.tenant_id == tenant_id,
        LeaveRequest.status == LeaveStatus.APPROVED,
        LeaveRequest.from_day <= day,
        LeaveRequest.until_day >= day,
    )
    proposed = select(AbsenceProposal.employee_id).where(
        AbsenceProposal.tenant_id == tenant_id, AbsenceProposal.on_day == day
    )
    found = db.scalars(
        select(Employee).where(
            Employee.tenant_id == tenant_id,
            # also who has notice and was at work that day (D-1725). The day is
            # gone by, so only the dates count: access closed since is no
            # question, or the last working day would never be proposed
            or_(
                Employee.status == "ACTIVE",
                and_(
                    Employee.status.in_(work.ENDED),
                    Employee.date_of_leaving >= day,
                    Employee.party_id.not_in(days_away(db, tenant_id, day)),
                ),
            ),
            Employee.date_of_joining <= day,
            Employee.id.not_in(noted),
            Employee.id.not_in(away),
            Employee.id.not_in(proposed),
        )
    ).all()
    for employee in found:
        db.add(
            AbsenceProposal(
                tenant_id=tenant_id,
                employee_id=employee.id,
                on_day=day,
                status="proposed",
            )
        )
    db.flush()
    return len(found)


def not_own_unopened(viewer: Viewer) -> Any:
    """A person never finds a case about themself that isn't opened to them."""
    return unopened_hidden_from(viewer.person_id)


def unopened_hidden_from(person_id: Any) -> Any:
    return or_(
        DisciplineCase.status != "draft",
        DisciplineCase.employee_id.not_in(
            select(Employee.id).where(Employee.party_id == person_id)
        ),
    )


# ── what each declared action runs ──────────────────────────────────────────


def _rule(run: Callable[..., None]) -> Callable[..., tuple[()]]:
    def rule(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
        db = object_session(record)
        assert db is not None
        run(db, record, value, UUID(locked.actor_id))
        return ()

    return rule


def create_change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Nobody plans their own promotion or transfer."""
    _not_one_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), values["employee_id"])
    ctx.db.add(
        StaffChange(id=record_id, tenant_id=ctx.tenant_id, status="planned", **values)
    )
    ctx.db.flush()
    return record_id


def cancel_change(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    change = ctx.db.get(StaffChange, UUID(str(record_id)), with_for_update=True)
    if change is None or change.tenant_id != ctx.tenant_id:
        raise _refused("The change is not there.")
    if change.status != "planned":
        raise _refused("Only a planned change is cancelled.")
    change.status = "cancelled"


def _confirm(db: Session, row: Any, value: Any, actor: UUID) -> None:
    _not_one_of(db, row.tenant_id, actor, row.employee_id)
    if not db.scalar(
        select(AttendanceDay.id).where(
            AttendanceDay.tenant_id == row.tenant_id,
            AttendanceDay.employee_id == row.employee_id,
            AttendanceDay.on_day == row.on_day,
        )
    ):
        db.add(
            AttendanceDay(
                tenant_id=row.tenant_id,
                employee_id=row.employee_id,
                on_day=row.on_day,
                status=Attended.ABSENT,
                noted=NotedBy.HR,
            )
        )


def _unconfirm(db: Session, row: Any, value: Any, actor: UUID) -> None:
    """Only the absent day a confirmation writes is taken off; a day noted any
    other way was there before and stays."""
    _not_one_of(db, row.tenant_id, actor, row.employee_id)
    written = db.scalar(
        select(AttendanceDay)
        .where(
            AttendanceDay.tenant_id == row.tenant_id,
            AttendanceDay.employee_id == row.employee_id,
            AttendanceDay.on_day == row.on_day,
            AttendanceDay.status == Attended.ABSENT,
            AttendanceDay.noted == NotedBy.HR,
            # a day with a clock-in is the person's, not the confirmation's
            AttendanceDay.came_at.is_(None),
        )
        .with_for_update()
    )
    if written is not None:
        db.delete(written)


def _not_working(
    db: Session, person: Employee, day: date, *whose: Callable[..., Any]
) -> bool:
    """Whether one of ``whose`` (``left``, ``away``) names them for ``day``: the
    day itself, not the status, so notice alone keeps nobody off it."""
    one = Employee.id == person.id
    return any(db.scalar(who(db, person.tenant_id, day).where(one)) for who in whose)


def _may_read_last_day(db: Session, tenant_id: UUID, actor: UUID) -> bool:
    tenant, party = db.get(Tenant, tenant_id), db.get(Party, actor)
    if tenant is None or party is None:  # a rule, not a person
        return False
    return authorize_party(db, tenant=tenant, party=party, code="people.last_day.read")


def _publish(db: Session, shift: Any, value: Any, actor: UUID) -> None:
    person = _employee(db, shift.tenant_id, shift.employee_id)
    day = shift.starts_at.astimezone(company_zone(db, shift.tenant_id)).date()
    if _not_working(db, person, day, left, away):
        # that they are leaving is said only to who may read the last day; one
        # sentence for leave, suspension and having left gives nothing away
        last = person.date_of_leaving
        ends = last is not None and day > last
        if ends and _may_read_last_day(db, shift.tenant_id, actor):
            raise _refused("Their employment ends before this shift.")
        raise _refused("They don't work that day.")
    shift.was_published = True
    publish_shift(db, shift)


def _cancel(db: Session, shift: Any, value: Any, actor: UUID) -> None:
    drop_shift(db, shift)


def _not_begun(shift: Any) -> None:
    """Pay can follow published shifts: worked hours never change hands."""
    if shift.starts_at <= datetime.now(UTC):
        raise _refused("This shift has already begun.")


def _swap(db: Session, swap: Any, value: Any, actor: UUID) -> None:
    shift = db.get(RotaShift, swap.shift_id, with_for_update=True)
    if shift is None or shift.status == "cancelled":
        raise _refused("That shift is not there any more.")
    _not_one_of(db, swap.tenant_id, actor, shift.employee_id, swap.to_employee_id)
    _not_begun(shift)
    colleague = _employee(db, swap.tenant_id, swap.to_employee_id)
    day = shift.starts_at.astimezone(company_zone(db, swap.tenant_id)).date()
    if colleague.status == EmployeeStatus.DRAFT or _not_working(
        db, colleague, day, left, away
    ):
        raise _refused("The colleague doesn't work that day.")
    shift.employee_id = swap.to_employee_id
    db.flush()
    if shift.status == "published":
        drop_shift(db, shift)
        publish_shift(db, shift)


def _ask_swap(locked: Any, shift: Any, value: Any, now: Any) -> tuple[RotaSwap, ...]:
    """A swap asked for one shift, naming the colleague by their e-mail. It only
    asks: who decides swaps moves the shift, as with one made by hand."""
    db = object_session(shift)
    assert db is not None
    _not_begun(shift)
    email = str(value.values.get("colleague") or "").strip().lower()
    found = db.scalars(
        select(Employee)
        .join(Party, Party.id == Employee.party_id)
        .where(
            Employee.tenant_id == shift.tenant_id,
            # whoever hasn't left, also away or under notice: "not known"
            # would say which of those a colleague is (D-1720)
            Employee.status != EmployeeStatus.DRAFT,
            Employee.party_id.not_in(
                left(db, shift.tenant_id, work.day_of(db, shift.tenant_id))
            ),
            Party.email == email,
        )
        .limit(2)
    ).all()
    if len(found) != 1:
        raise _refused("Nobody on the staff is known by that e-mail.")
    if found[0].id == shift.employee_id:
        raise _refused("The shift is already theirs.")
    if db.scalar(
        select(RotaSwap.id).where(
            RotaSwap.tenant_id == shift.tenant_id,
            RotaSwap.shift_id == shift.id,
            RotaSwap.status == "asked",
        )
    ):
        raise _refused("A swap of this shift is already waiting.")
    return (
        RotaSwap(
            tenant_id=shift.tenant_id,
            shift_id=shift.id,
            to_employee_id=found[0].id,
            status="asked",
        ),
    )


def _case(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _not_one_of(db, case.tenant_id, actor, case.employee_id)


def _answer_by(db: Session, case: Any) -> datetime | None:
    """Until when a decision waits for the person; ``None``: not at all."""
    days = resolve(db, CASE_ANSWER_DAYS, tenant_id=case.tenant_id)
    if not days or case.opened_at is None:
        return None
    return case.opened_at + timedelta(days=days)


def _answer_days(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict:
    """The last day to answer, while the case still waits for the answer."""
    waiting = db.scalars(
        select(DisciplineCase).where(
            DisciplineCase.tenant_id == scope.tenant_id,
            DisciplineCase.id.in_(ids),
            DisciplineCase.status == "opened",
        )
    )
    return {
        case.id: company_day(db, scope.tenant_id, until)
        for case in waiting
        if (until := _answer_by(db, case)) is not None
    }


ANSWER_BY: Final = computed(
    "answer_by",
    "Answer by",
    _answer_days,
    type=ColumnType.DATE,
    uses=Use.PAGE | Use.PICK,
)


def _open_case(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _case(db, case, value, actor)
    now = datetime.now(UTC)
    case.opened_at = now
    until = _answer_by(db, case) or now
    person = _employee(db, case.tenant_id, case.employee_id)
    # says neither the matter nor the word "discipline": mail is read elsewhere
    raise_notice(
        db,
        case.tenant_id,
        CASE_TO_ANSWER.code,
        key=f"{CASE_TO_ANSWER.code}:{case.id}",
        values={
            "name": person.employee_name,
            "day": f"{company_day(db, case.tenant_id, until):%-d %B}",
        },
        audiences={"person": [person.party_id]},
        now=now,
    )


def _answer(db: Session, case: Any, value: Any, actor: UUID) -> None:
    mine = work.staff_of(db, case.tenant_id, actor)
    if mine is None or mine.id != case.employee_id:
        raise _refused("Only the person the case is about answers it.")
    said = str(value.values.get("reply") or "").strip()
    if not said:
        raise _refused("Write your answer first.")
    case.answer, case.answered_at = said, datetime.now(UTC)


def _decide_case(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _case(db, case, value, actor)
    until = _answer_by(db, case)
    if case.answered_at is None and until is not None and datetime.now(UTC) < until:
        last = company_day(db, case.tenant_id, until)
        raise _refused(
            f"The person has until {last:%-d %B} to answer; decide after that "
            "or once they have answered."
        )
    case.outcome = str(value.values.get("decision") or "")


def _withdraw_decision(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _case(db, case, value, actor)
    why = str(value.values.get("grounds") or "").strip()
    if not why:
        raise _refused("Say why it is withdrawn.")
    now = datetime.now(UTC)
    case.withdrawn_why, case.withdrawn_at = why, now
    person = _employee(db, case.tenant_id, case.employee_id)
    raise_notice(
        db,
        case.tenant_id,
        DECISION_WITHDRAWN.code,
        key=f"{DECISION_WITHDRAWN.code}:{case.id}",
        values={
            "name": person.employee_name,
            "day": f"{company_day(db, case.tenant_id, now):%-d %B}",
        },
        audiences={"person": [person.party_id]},
        now=now,
    )


def _call_off(db: Session, event: Any, value: Any, actor: UUID) -> None:
    events.call_off(db, event, datetime.now(UTC))


def _say(db: Session, invitation: Any, value: Any, actor: UUID) -> None:
    why = events.answer_blocked(
        db, invitation, actor, company_day(db, invitation.tenant_id, datetime.now(UTC))
    )
    if why:
        raise _refused(why)


def _publish_description(db: Session, row: Any, value: Any, actor: UUID) -> None:
    competencies.replace_earlier(db, row)


#: (model, steps) for the application to wire.
STEPS: tuple[tuple[type, dict[str, Step]], ...] = (
    (
        AbsenceProposal,
        {
            "confirm": Step(rule=_rule(_confirm)),
            "take_back": Step(rule=_rule(_unconfirm)),
        },
    ),
    (
        RotaShift,
        {
            "publish": Step(rule=_rule(_publish)),
            "cancel": Step(rule=_rule(_cancel)),
            "ask_swap": Step(writes=(RotaSwap,), rule=_ask_swap),
        },
    ),
    (RotaSwap, {"approve": Step(rule=_rule(_swap))}),
    (HandbookDocument, {}),
    (JobDescription, {"publish": Step(rule=_rule(_publish_description))}),
    (CompanyEvent, {"cancel": Step(rule=_rule(_call_off))}),
    (
        EventInvitation,
        {"say_yes": Step(rule=_rule(_say)), "say_no": Step(rule=_rule(_say))},
    ),
    (
        DisciplineCase,
        {
            "open": Step(rule=_rule(_open_case)),
            "answer": Step(rule=_rule(_answer)),
            "decide": Step(rule=_rule(_decide_case)),
            "withdraw_decision": Step(rule=_rule(_withdraw_decision)),
            "close": Step(rule=_rule(_case)),
        },
    ),
)
