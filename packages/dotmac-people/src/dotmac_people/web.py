"""Three pages: my own, what waits for a decision, and HR's commands. The lists
of staff, contracts, leave and attendance are drawn from the definitions."""

from __future__ import annotations

from datetime import date, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.lists import list_slot
from dotmac_kernel.middleware.security_headers import allow_own_location
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_people import handover, work
from dotmac_people.contracts import PeopleError
from dotmac_people.leaving import COURSES, MY_LISTS, PAID_ROADS
from dotmac_people.models import Department, Designation, Employee
from dotmac_people.queries import team_of
from dotmac_people.records import (
    AttendanceAsk,
    AttendanceCorrection,
    AttendanceDay,
    CorrectionStatus,
    Dependant,
    EmploymentContract,
    Grade,
    LeaveRequest,
    LeaveType,
    Qualification,
    RequiredCourse,
)

router = APIRouter(prefix="/staff-work", tags=["web"])
list_slot(
    router,
    handover.LIST,
    name="people_handover",
    path="/handover",
    permission=handover.RIGHT,
)

HIRE = "people.employee.change"
END = "people.employee.end"
GRANT = "people.leave.grant"
SUSPEND = "people.suspension.change"
SIGN_INS = "access_admin.users.manage"
APPROVE_LEAVE = "people.leave.approve"
DECIDE_LEAVE = "people.leave.decide"
APPROVE_ATTENDANCE = "people.attendance.approve"
DECIDE_ATTENDANCE = "people.attendance.decide"
_NS = "people/admin/people/"
_MOST = 500


def static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates"


async def _form(request: Request) -> FormData:
    return await request.form()


def _text(form: FormData, name: str, most: int = 400) -> str:
    return str(form.get(name, ""))[:most].strip()


def _id(form: FormData, name: str) -> UUID:
    try:
        return UUID(_text(form, name, 64))
    except ValueError:
        raise work.Refused("Choose from the list.") from None


def _day(form: FormData, name: str) -> date:
    try:
        return date.fromisoformat(_text(form, name, 10))
    except ValueError:
        raise work.Refused("Enter the date.") from None


def _time(form: FormData, name: str) -> time | None:
    said = _text(form, name, 8)
    if not said:
        return None
    try:
        return time.fromisoformat(said)
    except ValueError:
        raise work.Refused("Enter the time.") from None


def _names(db: Session, tenant_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    return {
        party.id: party.display_name
        for party in db.scalars(
            select(Party).where(Party.tenant_id == tenant_id, Party.id.in_(ids))
        )
    }


def _staff_names(db: Session, tenant_id: UUID) -> dict[UUID, str]:
    """Staff id to "name (number)"."""
    rows = db.execute(
        select(Employee.id, Employee.employee_code, Party.display_name)
        .join(
            Party,
            (Party.tenant_id == Employee.tenant_id) & (Party.id == Employee.party_id),
        )
        .where(Employee.tenant_id == tenant_id)
        .order_by(Party.display_name)
        .limit(_MOST)
    )
    return {row[0]: f"{row[2]} ({row[1]})" for row in rows}


def _kinds(db: Session, tenant_id: UUID) -> dict[UUID, str]:
    rows = db.scalars(
        select(LeaveType)
        .where(LeaveType.tenant_id == tenant_id)
        .order_by(LeaveType.name)
    )
    return {row.id: row.name for row in rows}


def _word(db: Session, model: Any, tenant_id: UUID, row_id: UUID | None) -> str:
    if row_id is None:
        return ""
    found = db.scalar(
        select(model.name).where(model.tenant_id == tenant_id, model.id == row_id)
    )
    return found or ""


def _courses(
    db: Session, tenant_id: UUID, party_id: UUID
) -> list[tuple[str, str, date, date | None]]:
    """Their own certificates, where a course module is composed."""
    return [
        row
        for source in active_contributions(COURSES)
        for row in source.of(db, tenant_id, party_id)
    ]


def _required(
    db: Session, tenant_id: UUID, own: Employee
) -> list[tuple[str, date, str]]:
    """What their job title requires, and whether it is done."""
    if own.designation_id is None:
        return []
    wanted = db.scalars(
        select(RequiredCourse)
        .where(
            RequiredCourse.tenant_id == tenant_id,
            RequiredCourse.designation_id == own.designation_id,
            RequiredCourse.ended_on.is_(None),
        )
        .order_by(RequiredCourse.required_by)
    ).all()
    known = bool(active_contributions(COURSES))
    today = work.day_of(db, tenant_id)
    done = {
        slug
        for _, slug, _, expires in _courses(db, tenant_id, own.party_id)
        if expires is None or expires > today
    }
    return [
        (
            row.course_code,
            row.required_by,
            "Done"
            if row.course_code in done
            else (
                "Not known"
                if not known
                else ("Overdue" if row.required_by < today else "To do")
            ),
        )
        for row in wanted
    ]


def _me(
    request: Request,
    db: Session,
    tenant: Tenant,
    actor: Party,
    error: str | None = None,
) -> HTMLResponse:
    own = work.staff_of(db, tenant.id, actor.id)
    context: dict[str, Any] = {
        "active_nav": "my_work",
        **titled(request, "My work"),
        "employee": own,
        "error": error,
    }
    if own is not None:
        today = work.day_of(db, tenant.id)
        kinds = _kinds(db, tenant.id)
        manager = work.manager_to_ask(db, tenant.id, actor.id)
        context.update(
            department=_word(db, Department, tenant.id, own.department_id),
            job_title=_word(db, Designation, tenant.id, own.designation_id),
            manager=_names(db, tenant.id, {manager} if manager else set()).get(
                manager, ""
            )
            if manager
            else "",
            kinds=[(str(k), name) for k, name in kinds.items()],
            balances=[
                (name, work.balance(db, tenant.id, own.id, kind_id, today.year))
                for kind_id, name in kinds.items()
            ],
            requests=[
                (row, kinds.get(row.leave_type_id, ""))
                for row in db.scalars(
                    select(LeaveRequest)
                    .where(
                        LeaveRequest.tenant_id == tenant.id,
                        LeaveRequest.employee_id == own.id,
                    )
                    .order_by(LeaveRequest.from_day.desc())
                    .limit(20)
                )
            ],
            contracts=db.scalars(
                select(EmploymentContract)
                .where(
                    EmploymentContract.tenant_id == tenant.id,
                    EmploymentContract.employee_id == own.id,
                )
                .order_by(EmploymentContract.starts_on.desc())
            ).all(),
            days=db.scalars(
                select(AttendanceDay)
                .where(
                    AttendanceDay.tenant_id == tenant.id,
                    AttendanceDay.employee_id == own.id,
                    AttendanceDay.on_day >= today - timedelta(days=14),
                )
                .order_by(AttendanceDay.on_day.desc())
            ).all(),
            courses=[
                (title, issued, expires)
                for title, _, issued, expires in _courses(db, tenant.id, actor.id)
            ],
            required=_required(db, tenant.id, own),
            grade=_word(db, Grade, tenant.id, own.grade_id),
            dependants=db.scalars(
                select(Dependant)
                .where(
                    Dependant.tenant_id == tenant.id,
                    Dependant.employee_id == own.id,
                    Dependant.ended_on.is_(None),
                )
                .order_by(Dependant.name)
            ).all(),
            qualifications=db.scalars(
                select(Qualification)
                .where(
                    Qualification.tenant_id == tenant.id,
                    Qualification.employee_id == own.id,
                )
                .order_by(Qualification.subject)
            ).all(),
            ask_position=work.asks_location(db, tenant.id),
            asks=[
                (AttendanceAsk.COME_LATE.value, "Come late"),
                (AttendanceAsk.LEAVE_EARLY.value, "Leave early"),
            ],
        )
    if context.get("ask_position"):
        allow_own_location(request)
    context["my_lists"] = [
        (item.title, item.rows(db, tenant.id, actor.id))
        for item in active_contributions(MY_LISTS)
    ]
    response = render(request, _NS + "me.html", context)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/me", name="me", response_model=None)
def my_work(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> HTMLResponse:
    return _me(request, db, tenant, actor)


@router.post("/me", name="me_submit", response_model=None)
def my_work_submit(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    """Only ever the signed-in person's own: no staff id is read from the form."""
    action = _text(form, "action", 20)
    try:
        own = work.staff_of(db, tenant.id, actor.id)
        if own is None:
            raise work.Refused("You are not on the staff.")
        if action == "ask":
            work.ask_leave(
                db,
                tenant_id=tenant.id,
                actor=actor.id,
                employee_id=own.id,
                leave_type_id=_id(form, "leave_type"),
                first=_day(form, "first"),
                last=_day(form, "last"),
                half_day=form.get("half_day") == "true",
                reason=_text(form, "reason"),
            )
        elif action in ("check_in", "check_out"):
            latitude, longitude = (
                _text(form, "latitude", 24),
                _text(form, "longitude", 24),
            )
            work.check(
                db,
                tenant_id=tenant.id,
                actor=actor.id,
                leaving=action == "check_out",
                position=(latitude, longitude) if latitude and longitude else None,
                accuracy=_text(form, "accuracy", 24) or None,
            )
        elif action == "correct":
            work.ask_correction(
                db,
                tenant_id=tenant.id,
                actor=actor.id,
                first=_day(form, "first"),
                last=_day(form, "last"),
                explanation=_text(form, "explanation"),
                came=_time(form, "came"),
                left=_time(form, "left"),
            )
        elif action == "late_early":
            work.ask_late_early(
                db,
                tenant_id=tenant.id,
                actor=actor.id,
                ask=_text(form, "ask", 20),
                on=_day(form, "on"),
                explanation=_text(form, "explanation"),
            )
        else:
            raise work.Refused("There is no such action.")
    except PeopleError as exc:
        return _me(request, db, tenant, actor, str(exc))
    return RedirectResponse(surface_path(request, "me"), status_code=303)


def _can(db: Session, tenant: Tenant, actor: Party, code: str) -> bool:
    return authorize_party(db, tenant=tenant, party=actor, code=code)


def _paid_already(db: Session, tenant_id: UUID, row: Any) -> str:
    """For whoever decides: that those days were paid already."""
    employee = db.get(Employee, row.employee_id)
    if employee is None:
        return ""
    return " ".join(
        road.words(  # type: ignore[attr-defined]
            db, tenant_id, employee.party_id, row.from_day, row.until_day, False
        )
        for road in active_contributions(PAID_ROADS)
    )


def _decide(
    request: Request,
    db: Session,
    tenant: Tenant,
    actor: Party,
    error: str | None = None,
) -> HTMLResponse:
    """Nothing shows that the person may not decide: not the dates either."""
    staff = _staff_names(db, tenant.id)

    def waiting(model: Any, submitted: Any, any_of: str, mine: str) -> list[Any]:
        where = [model.tenant_id == tenant.id, model.status == submitted]
        if not _can(db, tenant, actor, any_of):
            if not _can(db, tenant, actor, mine):
                return []
            where.append(model.asked_party_id == actor.id)
        return list(
            db.scalars(
                select(model).where(*where).order_by(model.from_day).limit(_MOST)
            )
        )

    own = work.staff_of(db, tenant.id, actor.id)
    mine = None if own is None else own.id
    placed = (
        _placed(db, tenant, actor, mine) if work.asks_location(db, tenant.id) else []
    )
    response = render(
        request,
        _NS + "decide.html",
        {
            "active_nav": "leave_to_decide",
            **titled(request, "To decide"),
            "corrections": [
                (
                    row,
                    staff.get(row.employee_id, ""),
                    work.times_asked(db, row),
                    _paid_already(db, tenant.id, row),
                )
                for row in waiting(
                    AttendanceCorrection,
                    CorrectionStatus.SUBMITTED,
                    DECIDE_ATTENDANCE,
                    APPROVE_ATTENDANCE,
                )
                if row.employee_id != mine
            ],
            "placed": [(row, staff.get(row.employee_id, "")) for row in placed],
            "error": error,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _placed(
    db: Session, tenant: Tenant, actor: Party, mine: UUID | None
) -> list[AttendanceDay]:
    """This week's check-ins with their places, for who approves attendance: the
    manager sees those who report to them, others need the wider right."""
    every = _can(db, tenant, actor, DECIDE_ATTENDANCE)
    if not every and not _can(db, tenant, actor, APPROVE_ATTENDANCE):
        return []
    rows = db.scalars(
        select(AttendanceDay)
        .where(
            AttendanceDay.tenant_id == tenant.id,
            AttendanceDay.on_day >= work.day_of(db, tenant.id) - timedelta(days=7),
        )
        .order_by(AttendanceDay.on_day.desc())
        .limit(_MOST)
    ).all()
    rows = [row for row in rows if row.employee_id != mine]
    if every:
        return list(rows)
    theirs = set(
        db.scalars(
            select(Employee.id).where(
                Employee.tenant_id == tenant.id,
                Employee.id.in_(team_of(actor.id, work.day_of(db, tenant.id))),
            )
        )
    )
    return [row for row in rows if row.employee_id in theirs]


@router.get("/decide", name="decide", response_model=None)
def to_decide(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> HTMLResponse:
    return _decide(request, db, tenant, actor)


@router.post("/decide", name="decide_submit", response_model=None)
def to_decide_submit(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    what, verdict = _text(form, "what", 20), _text(form, "verdict", 10)
    try:
        if verdict not in ("approve", "refuse"):
            raise work.Refused("There is no such action.")
        if what == "correction":
            work.decide_correction(
                db,
                tenant_id=tenant.id,
                actor=actor.id,
                correction_id=_id(form, "id"),
                approve=verdict == "approve",
                any_of=_can(db, tenant, actor, DECIDE_ATTENDANCE),
                manager=_can(db, tenant, actor, APPROVE_ATTENDANCE),
            )
        else:
            raise work.Refused("There is no such action.")
    except PeopleError as exc:
        return _decide(request, db, tenant, actor, str(exc))
    return RedirectResponse(surface_path(request, "decide"), status_code=303)


__all__ = ["router", "template_dir"]
