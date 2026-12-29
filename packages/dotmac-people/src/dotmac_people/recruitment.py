"""Recruiting, first part: who sees what, and when it stops being seen.

A right alone shows no opening and no applicant: the person must recruit for
that opening, or hold the right that only a super administrator has. Off until
the company switches it on."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.access_links import end_links
from dotmac_kernel.audit_record import acting
from dotmac_kernel.dataset_query import company_today, computed, for_company
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.record_actions import Step
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_kind import action
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import (
    and_,
    exists,
    func,
    or_,
    select,
)
from sqlalchemy.orm import Session, object_session

from dotmac_people import staff_forms, work
from dotmac_people.handover import HandoverSource
from dotmac_people.models import Employee
from dotmac_people.records import (
    Answer,
    EmploymentContract,
    Interview,
    Interviewer,
    JobApplication,
    JobOffer,
    JobOpening,
    LeavingNotice,
    OpeningRecruiter,
)
from dotmac_people.settings import (
    RECRUITING,
    RECRUITMENT_KEPT_DAYS,
    RECRUITMENT_OFFER_DAYS,
    RECRUITMENT_PER_ADDRESS,
)
from dotmac_people.still_here import still_employed

SEES_ALL = "people.recruitment.read_all"
#: Destroying the details of old applications. Written and off: switching it on
#: is Michael's decision, so it is no setting anybody can change.
DESTROY: Final = False


def _still_seen() -> Any:
    return or_(
        JobOpening.kept_until.is_(None), JobOpening.kept_until >= company_today()
    )


def _mine(viewer: Viewer) -> Any:
    """The openings this person recruits for and that are still seen."""
    return (
        select(OpeningRecruiter.opening_id)
        .join(Employee, Employee.id == OpeningRecruiter.employee_id)
        .join(JobOpening, JobOpening.id == OpeningRecruiter.opening_id)
        .where(
            Employee.party_id == viewer.person_id,
            OpeningRecruiter.ended_on.is_(None),
            _still_seen(),
        )
    )


def _seats(viewer: Viewer) -> Any:
    """The interviews this person is an interviewer of, while still seen."""
    return (
        select(Interviewer.interview_id)
        .join(Employee, Employee.id == Interviewer.employee_id)
        .join(Interview, Interview.id == Interviewer.interview_id)
        .join(JobApplication, JobApplication.id == Interview.application_id)
        .join(JobOpening, JobOpening.id == JobApplication.opening_id)
        .where(Employee.party_id == viewer.person_id, _still_seen())
    )


def _applications_of(viewer: Viewer) -> Any:
    return select(JobApplication.id).where(
        or_(
            JobApplication.opening_id.in_(_mine(viewer)),
            JobApplication.id.in_(
                select(Interview.application_id).where(Interview.id.in_(_seats(viewer)))
            ),
        )
    )


def _about(person_id: UUID) -> Any:
    """The applications of this person themselves: by the link, or by the
    address they sign in with."""
    return select(JobApplication.id).where(
        or_(
            JobApplication.employee_id.in_(
                select(Employee.id).where(Employee.party_id == person_id)
            ),
            func.lower(JobApplication.email).in_(
                select(func.lower(Party.email)).where(
                    Party.id == person_id, Party.email.is_not(None)
                )
            ),
        )
    )


def _unless_super(viewer: Viewer, others: Any) -> Any:
    """``others`` for everybody, everything for a Super administrator."""
    return or_(
        others,
        exists(
            select(PartyRoleGrant.id)
            .join(
                Role,
                and_(
                    Role.tenant_id == PartyRoleGrant.tenant_id,
                    Role.id == PartyRoleGrant.role_id,
                ),
            )
            .where(
                PartyRoleGrant.party_id == viewer.person_id,
                Role.slug == SUPER_ROLE,
            )
        ),
    )


# A person finds nothing of their own application, whatever rights they hold;
# a Super administrator does, having every right.


def not_own_application(viewer: Viewer) -> Any:
    return _unless_super(viewer, JobApplication.id.not_in(_about(viewer.person_id)))


def not_own_interview(viewer: Viewer) -> Any:
    return _unless_super(
        viewer, Interview.application_id.not_in(_about(viewer.person_id))
    )


def not_own_note(viewer: Viewer) -> Any:
    theirs = select(Interview.id).where(
        Interview.application_id.in_(_about(viewer.person_id))
    )
    return _unless_super(viewer, Interviewer.interview_id.not_in(theirs))


def not_own_offer(viewer: Viewer) -> Any:
    return _unless_super(
        viewer, JobOffer.application_id.not_in(_about(viewer.person_id))
    )


def openings(viewer: Viewer) -> Any:
    return JobOpening.id.in_(_mine(viewer))


def recruiters(viewer: Viewer) -> Any:
    return OpeningRecruiter.opening_id.in_(_mine(viewer))


def applications(viewer: Viewer) -> Any:
    """Recruiters of the opening, and an interviewer for that applicant."""
    return JobApplication.id.in_(_applications_of(viewer))


def interviews(viewer: Viewer) -> Any:
    return or_(
        Interview.application_id.in_(
            select(JobApplication.id).where(
                JobApplication.opening_id.in_(_mine(viewer))
            )
        ),
        Interview.id.in_(_seats(viewer)),
    )


def notes(viewer: Viewer) -> Any:
    """The recruiters; one's own; the others of an interview only once one's
    own answer is written."""
    own = select(Employee.id).where(Employee.party_id == viewer.person_id)
    # A recruiter who interviews too writes their own before reading the others'.
    unwritten = (
        select(Interviewer.interview_id)
        .where(Interviewer.employee_id.in_(own), Interviewer.answer.is_(None))
        .correlate(None)
    )
    # Where no note can be written any more, none is waited for.
    over = (
        select(Interview.id)
        .join(JobApplication, JobApplication.id == Interview.application_id)
        .join(JobOpening, JobOpening.id == JobApplication.opening_id)
        .where(
            or_(
                Interview.status == "cancelled",
                JobApplication.status.not_in(LIVE),
                JobOpening.status.in_(("filled", "cancelled")),
            )
        )
        .correlate(None)
    )
    return or_(
        and_(
            Interviewer.interview_id.in_(
                select(Interview.id)
                .join(JobApplication, JobApplication.id == Interview.application_id)
                .where(JobApplication.opening_id.in_(_mine(viewer)))
            ),
            or_(
                Interviewer.employee_id.in_(own),
                Interviewer.interview_id.not_in(unwritten),
                Interviewer.interview_id.in_(over),
            ),
        ),
        and_(
            Interviewer.interview_id.in_(_seats(viewer)),
            or_(
                Interviewer.employee_id.in_(own),
                Interviewer.interview_id.in_(
                    _seats(viewer).where(Interviewer.answer.is_not(None))
                ),
                Interviewer.interview_id.in_(over),
            ),
        ),
    )


def offers(viewer: Viewer) -> Any:
    """The opening's recruiters only: an interviewer never sees an offer."""
    return JobOffer.application_id.in_(
        select(JobApplication.id).where(JobApplication.opening_id.in_(_mine(viewer)))
    )


def switched_on(ctx: ListContext) -> None:
    if not resolve(ctx.db, RECRUITING, tenant_id=ctx.tenant_id):
        raise ConflictError("Recruitment is not switched on.", code="blocked")


def _recruits(db: Session, tenant_id: UUID, person: Any, opening_id: UUID) -> bool:
    """A recruiter of the opening, or a holder of the right to see all."""
    viewer = Viewer(person.id, lambda code: False, "staff", db=db)
    recruiting = _mine(viewer).where(JobOpening.id == opening_id)
    if db.scalar(for_company(recruiting, db, tenant_id)) is not None:
        return True
    tenant = db.get(Tenant, tenant_id)
    return tenant is not None and authorize_party(
        db, tenant=tenant, party=person, code=SEES_ALL
    )


def theirs(ctx: ListContext, opening_id: UUID) -> JobOpening:
    """The opening, for who recruits for it; anything else is one refusal."""
    opening = ctx.db.scalar(
        select(JobOpening).where(
            JobOpening.tenant_id == ctx.tenant_id, JobOpening.id == opening_id
        )
    )
    person = ctx.db.get(Party, UUID(ctx.actor_id))
    if (
        opening is None
        or person is None
        or not _recruits(ctx.db, ctx.tenant_id, person, opening_id)
    ):
        raise ConflictError("There is no such opening.", code="blocked")
    return opening


def _decides(db: Session, application: Any, actor_id: UUID) -> None:
    """Choosing, rejecting and moving an applicant along is the recruiters': an
    interviewer only notes, and nobody acts on their own application."""
    person = db.get(Party, actor_id)
    if (
        application is None
        or person is None
        or (
            db.scalar(_about(actor_id).where(JobApplication.id == application.id))
            is not None
            and not is_super_administrator(db, application.tenant_id, actor_id)
        )
        or not _recruits(db, application.tenant_id, person, application.opening_id)
    ):
        raise ConflictError("Only a recruiter of the opening.", code="blocked")


def _application_step(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    db = object_session(record)
    assert db is not None
    _decides(db, record, UUID(locked.actor_id))
    return ()


def _interview_step(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    db = object_session(record)
    assert db is not None
    _decides(db, _application_of(db, record), UUID(locked.actor_id))
    return ()


def change_application(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = applies(ctx, record_id)
    for name, value in values.items():
        setattr(row, name, value)
    ctx.db.flush()


def change_interview(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(Interview, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such interview.", code="blocked")
    applies(ctx, row.application_id)
    for name, value in values.items():
        setattr(row, name, value)
    ctx.db.flush()


def open_one(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Whoever makes an opening recruits for it, or they would not see it."""
    switched_on(ctx)
    ctx.db.add(
        JobOpening(id=record_id, tenant_id=ctx.tenant_id, status="draft", **values)
    )
    ctx.db.flush()
    own = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    # whoever has no staff record would leave an opening nobody sees
    if own is None and not is_super_administrator(
        ctx.db, ctx.tenant_id, UUID(ctx.actor_id)
    ):
        raise ConflictError("Somebody on the staff makes an opening.", code="blocked")
    if own is not None:
        ctx.db.add(
            OpeningRecruiter(
                tenant_id=ctx.tenant_id,
                opening_id=record_id,
                employee_id=own.id,
                created_on=work.day_of(ctx.db, ctx.tenant_id),
            )
        )
        ctx.db.flush()
    return record_id


def add_recruiter(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    switched_on(ctx)
    theirs(ctx, UUID(str(values["opening_id"])))
    ctx.db.add(OpeningRecruiter(id=record_id, tenant_id=ctx.tenant_id, **values))
    ctx.db.flush()
    return record_id


LIVE: Final = ("new", "shortlisted", "interview", "chosen")


def _still_on(db: Session, application: Any) -> None:
    """Nothing is planned or noted for an applicant who is out, or an opening
    that is filled or cancelled. A closed one still interviews: it closes by
    itself on its closing day."""
    opening = db.get(JobOpening, application.opening_id)
    if application.status not in LIVE or opening.status in ("filled", "cancelled"):
        raise ConflictError("This is over.", code="blocked")


def change_recruiter(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(OpeningRecruiter, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such recruiter.", code="blocked")
    opening = theirs(ctx, row.opening_id)
    if (
        values.get("ended_on") is not None
        and opening.status in ("open", "on_hold")
        and not ctx.db.scalar(
            select(OpeningRecruiter.id)
            .join(Employee, Employee.id == OpeningRecruiter.employee_id)
            .where(
                still_employed(company_day(ctx.db, ctx.tenant_id, ctx.now)),
                OpeningRecruiter.tenant_id == ctx.tenant_id,
                OpeningRecruiter.opening_id == row.opening_id,
                OpeningRecruiter.id != row.id,
                OpeningRecruiter.ended_on.is_(None),
            )
        )
    ):
        raise ConflictError(
            "A running opening keeps a recruiter: name another first.", code="blocked"
        )
    for name, value in values.items():
        setattr(row, name, value)
    ctx.db.flush()


def _recruiting_for(db: Session, tenant_id: UUID, person: UUID) -> Any:
    return db.execute(
        select(OpeningRecruiter, JobOpening.title)
        .join(Employee, Employee.id == OpeningRecruiter.employee_id)
        .join(JobOpening, JobOpening.id == OpeningRecruiter.opening_id)
        .where(
            OpeningRecruiter.tenant_id == tenant_id,
            Employee.party_id == person,
            OpeningRecruiter.ended_on.is_(None),
            JobOpening.status.in_(("draft", "open", "on_hold")),
        )
    ).all()


def _held_seats(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    return [
        (str(seat.id), title) for seat, title in _recruiting_for(db, tenant_id, person)
    ]


def _may_take_over(ctx: ListContext, from_party: UUID, to_party: UUID) -> None:
    """Only a leaver's openings, and only to somebody who holds the recruiter's
    right: otherwise this would be a way to read applicants."""
    leaver = work.staff_of(ctx.db, ctx.tenant_id, from_party)
    leaving = leaver is not None and (
        leaver.date_of_leaving is not None
        or ctx.db.scalar(
            select(LeavingNotice.id).where(
                LeavingNotice.tenant_id == ctx.tenant_id,
                LeavingNotice.employee_id == leaver.id,
                LeavingNotice.withdrawn_on.is_(None),
            )
        )
        is not None
    )
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person = ctx.db.get(Party, to_party)
    if not leaving:
        raise ConflictError("They are not leaving.", code="blocked")
    if (
        tenant is None
        or person is None
        or not authorize_party(
            ctx.db, tenant=tenant, party=person, code="people.job_application.change"
        )
    ):
        raise ConflictError("They may not recruit.", code="blocked")


def _give_seat(ctx: ListContext, key: str, from_party: UUID, to_party: UUID) -> None:
    _may_take_over(ctx, from_party, to_party)
    to = work.staff_of(ctx.db, ctx.tenant_id, to_party)
    for seat, _ in _recruiting_for(ctx.db, ctx.tenant_id, from_party):
        if str(seat.id) != key or to is None:
            continue
        held = ctx.db.scalar(
            select(OpeningRecruiter).where(
                OpeningRecruiter.tenant_id == ctx.tenant_id,
                OpeningRecruiter.opening_id == seat.opening_id,
                OpeningRecruiter.employee_id == to.id,
            )
        )
        if held is None:
            ctx.db.add(
                OpeningRecruiter(
                    tenant_id=ctx.tenant_id,
                    opening_id=seat.opening_id,
                    employee_id=to.id,
                    created_on=work.day_of(ctx.db, ctx.tenant_id),
                )
            )
        else:
            held.ended_on = None
        seat.ended_on = work.day_of(ctx.db, ctx.tenant_id)
        ctx.db.flush()
        return
    raise ConflictError("That opening can't be handed over.", code="blocked")


HANDOVER_SEATS: Final = HandoverSource(
    "recruiting",
    "Job openings they recruit for",
    "people.opening_recruiter.change",
    _held_seats,
    _give_seat,
)


def enter(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """An application a recruiter enters for somebody."""
    switched_on(ctx)
    opening = theirs(ctx, UUID(str(values["opening_id"])))
    if opening.status not in ("open", "on_hold"):
        raise ConflictError("This opening takes no applications.", code="blocked")
    email = str(values.get("email") or "").strip().lower()
    most = int(resolve(ctx.db, RECRUITMENT_PER_ADDRESS, tenant_id=ctx.tenant_id))
    held = ctx.db.scalar(
        select(func.count())
        .select_from(JobApplication)
        .where(
            JobApplication.tenant_id == ctx.tenant_id,
            JobApplication.opening_id == opening.id,
            func.lower(JobApplication.email) == email,
        )
    )
    if (held or 0) >= most:
        raise ConflictError(
            "This address has as many applications here as are kept.",
            code="blocked",
        )
    days = int(resolve(ctx.db, RECRUITMENT_KEPT_DAYS, tenant_id=ctx.tenant_id))
    known = [party for party, _ in staff_forms.find_people(ctx, email)]
    colleague = ctx.db.scalar(
        select(Employee.id).where(
            Employee.tenant_id == ctx.tenant_id, Employee.party_id.in_(known)
        )
    )
    ctx.db.add(
        JobApplication(
            employee_id=colleague,
            id=record_id,
            tenant_id=ctx.tenant_id,
            status="new",
            agreed_days=days,
            **values,
        )
    )
    ctx.db.flush()
    return record_id


def applies(ctx: ListContext, application_id: UUID) -> JobApplication:
    found = ctx.db.scalar(
        select(JobApplication).where(
            JobApplication.tenant_id == ctx.tenant_id,
            JobApplication.id == application_id,
        )
    )
    if found is None:
        raise ConflictError("There is no such opening.", code="blocked")
    theirs(ctx, found.opening_id)
    _decides(ctx.db, found, UUID(ctx.actor_id))
    return found


def plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    switched_on(ctx)
    _still_on(ctx.db, applies(ctx, UUID(str(values["application_id"]))))
    ctx.db.add(
        Interview(id=record_id, tenant_id=ctx.tenant_id, status="planned", **values)
    )
    ctx.db.flush()
    return record_id


def ask_to_interview(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    switched_on(ctx)
    interview = ctx.db.scalar(
        select(Interview).where(
            Interview.tenant_id == ctx.tenant_id,
            Interview.id == UUID(str(values["interview_id"])),
        )
    )
    if interview is None:
        raise ConflictError("There is no such opening.", code="blocked")
    _still_on(ctx.db, applies(ctx, interview.application_id))
    if interview.status == "cancelled":
        raise ConflictError("This is over.", code="blocked")
    ctx.db.add(Interviewer(id=record_id, tenant_id=ctx.tenant_id, **values))
    ctx.db.flush()
    return record_id


def write_note(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    """Only the interviewer's own, and only once: a note read by the others is
    not changed afterwards."""
    switched_on(ctx)
    seat = ctx.db.get(Interviewer, UUID(str(record_id)), with_for_update=True)
    own = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if (
        seat is None
        or seat.tenant_id != ctx.tenant_id
        or own is None
        or seat.employee_id != own.id
    ):
        raise ConflictError("Only the interviewer writes this note.", code="blocked")
    if seat.answer is not None:
        raise ConflictError("The note is written.", code="blocked")
    if ctx.db.scalar(
        select(Interview.id).where(
            Interview.id == seat.interview_id,
            Interview.application_id.in_(_about(UUID(ctx.actor_id))),
        )
    ) and not is_super_administrator(ctx.db, ctx.tenant_id, UUID(ctx.actor_id)):
        raise ConflictError("Only the interviewer writes this note.", code="blocked")
    interview = ctx.db.get(Interview, seat.interview_id)
    if interview.status == "cancelled":
        raise ConflictError("This is over.", code="blocked")
    _still_on(ctx.db, ctx.db.get(JobApplication, interview.application_id))
    seat.note = str(values["my_note"]).strip()
    seat.answer = Answer(str(values["my_answer"])).value
    ctx.db.flush()


def _answers(ctx: ListContext) -> list[tuple[str, str]]:
    return [("yes", "Yes"), ("no", "No"), ("not_sure", "Not sure")]


NOTE_ACTIONS: Final = (
    action(
        "write_note",
        T("people.action.write_note", "Write my note"),
        "people.interviewer.note",
        write_note,
        ask=(
            ActionField(
                "my_note",
                T("people.field.interview_note", "Note"),
                "textarea",
                required=True,
            ),
            ActionField(
                "my_answer",
                T("people.field.interview_answer", "Take them on?"),
                "select",
                required=True,
                options=_answers,
            ),
        ),
    ),
)


def follow(db: Session, row: Any, step: str, to: str, cause: str) -> None:
    """A step nobody pressed: the status moves by its declared action."""
    # imported here: the manifest stands on this file
    from dotmac_people.manifest import module

    with acting(db, module, type(row), step, cause=cause):
        row.status = to


def close_past(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Past its closing day an opening closes by itself."""
    past = select(JobOpening).where(
        JobOpening.tenant_id == tenant_id,
        JobOpening.status.in_(("open", "on_hold")),
        JobOpening.closes_on < company_day(db, tenant_id, now),
    )
    for opening in db.scalars(past.with_for_update()).all():
        follow(db, opening, "close", "closed", "closing_day_past")
        _set_end(db, opening, opening.closes_on)


def _set_end(db: Session, opening: Any, closed_on: date) -> None:
    """The number of days is the one of the day it closes, and never more than
    an applicant agreed to: a later change of the setting lengthens nothing."""
    days = int(resolve(db, RECRUITMENT_KEPT_DAYS, tenant_id=opening.tenant_id))
    agreed = db.scalar(
        select(func.min(JobApplication.agreed_days)).where(
            JobApplication.tenant_id == opening.tenant_id,
            JobApplication.opening_id == opening.id,
        )
    )
    opening.kept_until = closed_on + timedelta(days=min(days, agreed or days))
    for application in db.scalars(
        select(JobApplication).where(
            JobApplication.tenant_id == opening.tenant_id,
            JobApplication.opening_id == opening.id,
        )
    ):
        application.seen_until = opening.kept_until


def _ends(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    db = object_session(record)
    assert db is not None
    _set_end(db, record, work.day_of(object_session(record), record.tenant_id))
    return ()


def _switched_on(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    db = object_session(record)
    assert db is not None
    if not resolve(db, RECRUITING, tenant_id=record.tenant_id):
        raise ConflictError("Recruitment is not switched on.", code="blocked")
    if record.closes_on is None or record.closes_on < work.day_of(
        object_session(record), record.tenant_id
    ):
        raise ConflictError("Say a closing day that is to come.", code="blocked")
    # running again: the end of an earlier closing no longer holds
    record.kept_until = None
    for application in db.scalars(
        select(JobApplication).where(
            JobApplication.tenant_id == record.tenant_id,
            JobApplication.opening_id == record.id,
        )
    ):
        application.seen_until = None
    return ()


def make_offer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    switched_on(ctx)
    application = applies(ctx, UUID(str(values["application_id"])))
    if application.status != "chosen":
        raise ConflictError("Choose the applicant first.", code="blocked")
    if ctx.db.scalar(
        select(JobOffer.id).where(
            JobOffer.tenant_id == ctx.tenant_id,
            JobOffer.application_id == application.id,
            JobOffer.status.in_(("draft", "sent", "accepted")),
        )
    ):
        raise ConflictError("This applicant has an offer already.", code="blocked")
    ctx.db.add(
        JobOffer(id=record_id, tenant_id=ctx.tenant_id, status="draft", **values)
    )
    ctx.db.flush()
    return record_id


def _application_of(db: Session, line: Any) -> Any:
    return db.scalar(
        select(JobApplication)
        .where(
            JobApplication.tenant_id == line.tenant_id,
            JobApplication.id == line.application_id,
        )
        .with_for_update()
    )


def _send(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    db = object_session(record)
    assert db is not None
    application = _application_of(db, record)
    if application is None or application.status != "chosen":
        raise ConflictError("The applicant is no longer chosen.", code="blocked")
    if record.valid_until is None:
        days = int(resolve(db, RECRUITMENT_OFFER_DAYS, tenant_id=record.tenant_id))
        record.valid_until = work.day_of(
            object_session(record), record.tenant_id
        ) + timedelta(days=days)
    if record.valid_until < work.day_of(object_session(record), record.tenant_id):
        raise ConflictError("The day to answer by is past.", code="blocked")
    return ()


def _yes(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    if record.valid_until is not None and record.valid_until < work.day_of(
        object_session(record), record.tenant_id
    ):
        raise ConflictError("The offer has expired.", code="blocked")
    record.answered_on = work.day_of(object_session(record), record.tenant_id)
    return ()


def _no(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    record.answered_on = work.day_of(object_session(record), record.tenant_id)
    return ()


def _take_back(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
    if record.employee_id is not None:
        raise ConflictError("The applicant is hired already.", code="blocked")
    return ()


def expire_offers(db: Session, tenant_id: UUID, now: datetime) -> None:
    past = select(JobOffer).where(
        JobOffer.tenant_id == tenant_id,
        JobOffer.status == "sent",
        JobOffer.valid_until < company_day(db, tenant_id, now),
    )
    for offer in db.scalars(past.with_for_update()).all():
        follow(db, offer, "expire", "expired", "answer_day_past")


def _names(name: str) -> tuple[str, str]:
    first, _, last = name.strip().partition(" ")
    if not last.strip():
        raise ConflictError("Write both names on the application.", code="blocked")
    return first, last.strip()


def hire(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    """The accepted applicant becomes a person and an employee once, by people's
    own hire: a person already known by the address is named and never joined
    without a tick. What the offer and application say is not typed again."""
    switched_on(ctx)
    offer = ctx.db.get(JobOffer, UUID(str(record_id)), with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such offer.", code="blocked")
    applies(ctx, offer.application_id)
    application = _application_of(ctx.db, offer)
    if offer.status != "accepted":
        raise ConflictError("The applicant has not said yes.", code="blocked")
    if offer.employee_id is not None or application.status != "chosen":
        raise ConflictError("The applicant is hired already.", code="blocked")
    opening = ctx.db.get(JobOpening, application.opening_id)
    use = values.get("use_them") in (True, "true", "on")
    first, last = ("", "") if use else _names(application.name)
    said = {
        **values,
        "contact": application.email,
        "first_name": first,
        "last_name": last,
        "joined_on": offer.starts_on.isoformat(),
        "in_department": opening.department_id,
        "as_title": offer.designation_id or opening.designation_id,
        "on_terms": offer.employment_type_id,
    }
    employee_id = staff_forms.hire(ctx, uuid4(), said)
    ctx.db.add(
        EmploymentContract(
            tenant_id=ctx.tenant_id,
            employee_id=employee_id,
            reference=f"Offer accepted {offer.answered_on.isoformat()}",
            starts_on=offer.starts_on,
            ends_on=offer.ends_on,
            notice_days=offer.notice_days,
        )
    )
    offer.employee_id = application.employee_id = employee_id
    ctx.db.flush()
    follow(ctx.db, application, "hired", "hired", "offer_hired")


def _on_staff(db: Session, tenant_id: UUID, email: str) -> Any:
    """The working staff member whose person has this address."""
    if not email:
        return None
    return db.scalar(
        select(Employee)
        .join(Party, Party.id == Employee.party_id)
        .where(
            Employee.tenant_id == tenant_id,
            still_employed(work.day_of(db, tenant_id)),
            func.lower(Party.email) == email.lower(),
        )
    )


def on_staff_already(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    """An accepted offer of somebody who moves inside, or was taken on again by
    people's own action: nobody is made twice, and their record is theirs to
    change."""
    switched_on(ctx)
    offer = ctx.db.get(JobOffer, UUID(str(record_id)), with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id:
        raise ConflictError("There is no such offer.", code="blocked")
    applies(ctx, offer.application_id)
    application = _application_of(ctx.db, offer)
    if offer.status != "accepted" or application.status != "chosen":
        raise ConflictError("Only an accepted offer is finished.", code="blocked")
    found = _on_staff(ctx.db, ctx.tenant_id, application.email)
    if found is None:
        raise ConflictError("No working staff member has this address.", code="blocked")
    offer.employee_id = application.employee_id = found.id
    ctx.db.flush()
    follow(ctx.db, application, "hired", "hired", "offer_hired")


def recruiter_persons(db: Session, tenant_id: UUID, opening_id: UUID) -> set[UUID]:
    """The persons who recruit for the opening and still work here."""
    return set(
        db.scalars(
            select(Employee.party_id)
            .join(OpeningRecruiter, OpeningRecruiter.employee_id == Employee.id)
            .where(
                OpeningRecruiter.tenant_id == tenant_id,
                OpeningRecruiter.opening_id == opening_id,
                still_employed(work.day_of(db, tenant_id)),
            )
        )
    )


def _field(name: str, label: str, kind: str, required: bool) -> ActionField:
    return ActionField(name, T(f"people.field.{name}", label), kind, required=required)


HIRE_ACTIONS: Final = (
    action(
        "on_staff_already",
        T("people.action.on_staff_already", "On the staff already"),
        "people.employee.change",
        on_staff_already,
        confirm=T(
            "people.action.on_staff_already.effect",
            "The offer counts as hired; their staff record stays as it is.",
        ),
    ),
    action(
        "hire",
        T("people.action.hire_applicant", "Hire"),
        "people.employee.change",
        hire,
        ask=(
            _field("staff_number", "Staff number", "text", True),
            _field("use_them", "Use this person", "checkbox", False),
            _field(
                "somebody_else", "Somebody else with the same name", "checkbox", False
            ),
            _field("work_email", "Work e-mail", "email", False),
            _field("their_mailbox", "It is their work mailbox", "checkbox", False),
        ),
    ),
)


def _scanned(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    road = record_files_road()
    if road is None or road.staff_named is None:
        return {}
    ctx: Any = SimpleNamespace(
        db=db,
        tenant_id=scope.tenant_id,
        actor_id=str(viewer.person_id),
        actor=None,
        can=viewer.holds,
    )
    return {
        one: "Not checked for viruses"
        for one in ids
        if road.staff_named(ctx, "people.job_application", one)
    }


FILES_WARNING: Final = computed("files_checked", "Files", _scanned)


def destroy_past(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Takes the details out of applications past their time, and their files
    off them. Does nothing while `DESTROY` is off."""
    if not DESTROY or removal_held(db, tenant_id):  # a legal hold
        return
    road = record_files_road()
    ctx: Any = SimpleNamespace(db=db, tenant_id=tenant_id, now=now)
    for application in db.scalars(
        select(JobApplication)
        .where(
            JobApplication.tenant_id == tenant_id,
            JobApplication.seen_until < company_day(db, tenant_id, now),
            JobApplication.destroyed_on.is_(None),
        )
        .with_for_update()
    ):
        application.name, application.email = "Removed", ""
        application.phone = application.letter = application.answers = None
        application.destroyed_on = company_day(db, tenant_id, now)
        end_links(
            db,
            tenant_id=tenant_id,
            purpose="people.job_application",
            record_id=application.id,
        )
        if road is not None and road.release_all is not None:
            road.release_all(ctx, "people.job_application", application.id)
        for seat in db.scalars(
            select(Interviewer)
            .join(Interview, Interview.id == Interviewer.interview_id)
            .where(Interview.application_id == application.id)
        ):
            seat.note = None
        for offer in db.scalars(
            select(JobOffer).where(JobOffer.application_id == application.id)
        ):
            offer.pay = offer.terms = None


STEPS: tuple[tuple[type, dict[str, Step]], ...] = (
    (
        JobOpening,
        {
            "open": Step(rule=_switched_on),
            "close": Step(rule=_ends),
            "fill": Step(rule=_ends),
            "cancel": Step(rule=_ends),
        },
    ),
    (
        JobApplication,
        {
            name: Step(rule=_application_step)
            for name in (
                "shortlist",
                "interview",
                "choose",
                "not_taken",
                "withdraw",
            )
        },
    ),
    (
        Interview,
        {name: Step(rule=_interview_step) for name in ("held", "call_off")},
    ),
    (
        JobOffer,
        {
            "send": Step(rule=_send),
            "accept": Step(rule=_yes),
            "decline": Step(rule=_no),
            "withdraw": Step(rule=_take_back),
        },
    ),
)
