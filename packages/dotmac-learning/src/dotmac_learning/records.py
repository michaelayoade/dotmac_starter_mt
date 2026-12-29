"""Training as declared kinds: courses, classes, class sessions and certificates.
The people in a class are added and removed from the class itself. The tables are
the module's own and unchanged; every form and action runs the module's own
command."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import (
    BIN,
    EVERYONE_WITH_THE_RIGHT,
    existing,
    flag,
    kept,
    link,
    moment,
    none,
    running,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype_resource import Resource, resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    ActionField,
    FieldErrors,
    ListContext,
)
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from pydantic import ValidationError
from sqlalchemy import select

from dotmac_learning import (
    attendance_completion,
    certificates,
    curriculum,
    references,
    roster,
    scheduling,
    settings,
    skill_points,
    tracks,
)
from dotmac_learning.attendance_models import SessionAttendance
from dotmac_learning.bank_activity_contracts import BankActivityTerms
from dotmac_learning.curriculum_contracts import AuthorChapterCommand, CourseCreate
from dotmac_learning.curriculum_models import Chapter
from dotmac_learning.delivery_contracts import (
    CancelSessionCommand,
    CreateSessionCommand,
)
from dotmac_learning.delivery_models import ClassSession
from dotmac_learning.models import Activity, Certificate, Course
from dotmac_learning.participation_contracts import (
    AdmissionEnrollmentInitialState,
    EnsureAdmissionEnrollmentCommand,
    ParticipationNotFound,
    RosterAuthority,
    RosterStateCommand,
)
from dotmac_learning.participation_models import (
    Cohort,
    Enrollment,
    Track,
    TrackCourse,
)
from dotmac_learning.progress_contracts import CertificateCommand

_PAGE: Final = Use.LIST | Use.PAGE
_FOUND: Final = _PAGE | Use.SEARCH | Use.FILTER
_PICKED: Final = _PAGE | Use.FILTER
_WRITTEN: Final = Use.CREATE | Use.CHANGE
_ONCE: Final = _PAGE | Use.CREATE


def _kind(code: str, kind: str, name: str, *running_in: str, **more: Any) -> Any:
    return declare_kind(
        kind,
        name,
        read=f"learning.{code}.read",
        change=f"learning.{code}.change",
        lifecycle=running("status", *running_in),
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,
    )


existing(
    Course,
    _kind(
        "course",
        "learning_course",
        "Course",
        "draft",
        "published",
        title="title",
        ends=kept("Enrolments and certificates point to it."),
    ),
    forms=True,
    slug=text("Code", 63, uses=_FOUND | Use.CREATE),
    title=text("Title", 200, uses=_FOUND | _WRITTEN),
    discipline=text("Subject", 40, uses=_PICKED | _WRITTEN),
    listed=flag("In the public catalogue", False, uses=Use.PAGE | _WRITTEN),
    certificate_validity_days=whole(
        "Days a certificate lasts", minimum=1, uses=Use.PAGE | _WRITTEN
    ),
    attendance_completes=flag(
        "Attendance completes it, pass mark or not", False, uses=Use.PAGE | _WRITTEN
    ),
    status=text("Status", 20, uses=_PICKED),
)
existing(
    Cohort,
    _kind(
        "class",
        "learning_class",
        "Training class",
        "active",
        ends=kept("Attendance and results point to it."),
    ),
    forms=True,
    name=text("Name", 120, uses=_FOUND | _WRITTEN),
    discipline=text("Subject", 40, uses=_PICKED | _WRITTEN),
    course_id=link("learning_course", "Counts towards course", uses=_WRITTEN),
    status=text("Status", 20, uses=_PICKED),
)
existing(
    ClassSession,
    _kind(
        "session",
        "learning_session",
        "Class session",
        "scheduled",
        title="title",
        ends=kept("Attendance points to it."),
    ),
    forms=True,
    cohort_id=link("learning_class", "Class", uses=_ONCE),
    title=text("Title", 200, uses=_FOUND | Use.CREATE),
    starts_at=moment("Starts", uses=_PICKED | Use.CREATE),
    ends_at=moment("Ends", uses=Use.PAGE | Use.CREATE),
    location=text("Place", 160, uses=Use.PAGE | Use.CREATE),
    status=text("Status", 20, uses=_PICKED),
)
existing(
    Certificate,
    declare_kind(
        "learning_certificate",
        "Certificate",
        read="learning.certificate.read",
        change="learning.certificate.change",
        lifecycle=running("serial", "issued"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="serial",
        ends=kept("A credential a person holds."),
    ),
    serial=text("Number", 32, uses=_FOUND),
    course_id=link("learning_course", "Course", uses=_PICKED),
    issued_at=moment("Issued", uses=_PICKED),
    expires_at=moment("Expires", uses=_PICKED),
)


existing(
    Chapter,
    declare_kind(
        "learning_lesson",
        "Lesson",
        read="learning.lesson.read",
        change="learning.lesson.change",
        lifecycle=none("kept or removed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        # pictures and handouts that go with the lesson
        files=True,
        ends=BIN,
    ),
    forms=True,
    course_id=link("learning_course", "Course", uses=_ONCE | Use.FILTER),
    number=whole("Number", minimum=1, uses=_ONCE),
    part=text("Part", 20, uses=_PAGE | _WRITTEN),
    title=text("Title", 200, uses=_FOUND | _WRITTEN),
    body_md=text("Text", uses=Use.PAGE | _WRITTEN),
)


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _people(ctx: ListContext) -> list[tuple[str, str]]:
    found = ctx.db.execute(
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Party.is_active.is_(True),
            Party.party_type == PartyType.person,
        )
        .order_by(Party.display_name)
        .limit(500)
    ).all()
    return [(str(key), name) for key, name in found]


_PERSON: Final = ActionField(
    "person",
    T("learning.field.person", "Person"),
    "select",
    required=True,
    options=_people,
)


def _person(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    chosen = str(values["person"])
    if chosen not in {key for key, _ in _people(ctx)}:
        raise _blocked("Choose a person.")
    return UUID(chosen)


def _mine(ctx: ListContext, model: Any, record_id: Any) -> Any:
    row = ctx.db.get(model, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise _blocked("This record was not found.")
    return row


def _named(model: Any) -> Any:
    def read(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
        return dict(
            db.execute(
                select(model.id, Party.display_name)
                .join(Party, Party.id == model.person_id)
                .where(model.id.in_(ids))
            ).all()
        )

    return read


def _new_course(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = CourseCreate(
        tenant_id=ctx.tenant_id,
        slug=values["slug"],
        title=values["title"],
        discipline=values["discipline"],
        listed=bool(values.get("listed")),
        certificate_validity_days=values.get("certificate_validity_days"),
    )
    try:
        made = curriculum.create_course(ctx.db, command).id
    except ValueError as exc:
        raise _blocked(str(exc)) from exc
    if values.get("attendance_completes"):
        _mine(ctx, Course, str(made)).attendance_completes = True
        ctx.db.flush()
    return made


def _set_skill(ctx: ListContext, record_id: str, values: Any) -> None:
    """Which skill completing the course earns; nothing chosen: none."""
    chosen = str(values.get("skill") or "")
    if chosen and chosen not in {key for key, _ in _skills(ctx)}:
        raise _blocked("Choose a skill.")
    _mine(ctx, Course, record_id).skill_id = UUID(chosen) if chosen else None
    ctx.db.flush()


def _skills(ctx: ListContext) -> list[tuple[str, str]]:
    return skill_points.choices(ctx.db, ctx.tenant_id)


def _skill_names(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[str, str]:
    names = dict(skill_points.choices(db, scope.tenant_id))
    return {
        str(course): names.get(str(skill), "")
        for course, skill in db.execute(
            select(Course.id, Course.skill_id).where(
                Course.tenant_id == scope.tenant_id,
                Course.id.in_(ids),
                Course.skill_id.is_not(None),
            )
        )
    }


def _plain_html(said: str) -> str:
    """Paragraphs only; everything typed is escaped."""
    return "".join(
        f"<p>{html.escape(part)}</p>" for part in said.split("\n\n") if part.strip()
    )


def _write_lesson(
    ctx: ListContext, course_id: UUID, number: int, values: Mapping[str, Any]
) -> UUID:
    try:
        command = AuthorChapterCommand(
            tenant_id=ctx.tenant_id,
            course_id=course_id,
            number=number,
            title=values["title"],
            part=values.get("part") or "",
            body_md=values.get("body_md") or "",
        )
        return curriculum.author_chapter(
            ctx.db, command, render_markdown=_plain_html
        ).id
    except ValueError as exc:
        raise _blocked(str(exc)) from exc


def _new_lesson(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    course_id = UUID(str(values["course_id"]))
    number = int(values["number"])
    # writing by number replaces: a new lesson takes a free one
    if ctx.db.scalar(
        select(Chapter.id).where(
            Chapter.tenant_id == ctx.tenant_id,
            Chapter.course_id == course_id,
            Chapter.number == number,
        )
    ):
        raise _blocked("The course has a lesson of that number already.")
    return _write_lesson(ctx, course_id, number, values)


def _change_lesson(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, Chapter, record_id)
    if row.body_html and not row.body_md:
        raise _blocked("This lesson was imported; it is not rewritten here.")
    held = {"title": row.title, "part": row.part, "body_md": row.body_md}
    _write_lesson(ctx, row.course_id, row.number, {**held, **values})


def _remove_lesson(ctx: ListContext, record_id: str, values: Any) -> None:
    row = _mine(ctx, Chapter, record_id)
    try:
        curriculum.delete_chapter(
            ctx.db,
            tenant_id=ctx.tenant_id,
            course_id=row.course_id,
            chapter_id=row.id,
            actor_id=UUID(ctx.actor_id),
            now=ctx.now,
        )
    except ValueError as exc:
        raise _blocked(str(exc)) from exc


def _publish(ctx: ListContext, record_id: str, values: Any) -> None:
    course = _mine(ctx, Course, record_id)
    if course.status == "published":
        raise _blocked("The course is published already.")
    course.status = "published"


def _unpublish(ctx: ListContext, record_id: str, values: Any) -> None:
    course = _mine(ctx, Course, record_id)
    if course.status != "published":
        raise _blocked("Only a published course is withdrawn.")
    course.status = "draft"


def _certificate(ctx: ListContext, record_id: str, values: Any) -> None:
    command = CertificateCommand(
        tenant_id=ctx.tenant_id,
        person_id=_person(ctx, values),
        course_id=_mine(ctx, Course, record_id).id,
        now=ctx.now,
    )
    try:
        certificates.issue_certificate(ctx.db, command)
    except ValueError as exc:
        raise _blocked(str(exc)) from exc


def _end_validity(ctx: ListContext, record_id: str, values: Any) -> None:
    """A certificate is never removed: its validity ends on a day."""
    row = _mine(ctx, Certificate, record_id)
    until = datetime.combine(
        date.fromisoformat(str(values["end_day"])),
        time(),
        tzinfo=company_zone(ctx.db, ctx.tenant_id),
    )
    if row.expires_at is not None and row.expires_at <= until:
        raise _blocked("Its validity ends before that already.")
    row.expires_at = until


def _new_class(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    ctx.db.add(
        Cohort(
            id=record_id,
            tenant_id=ctx.tenant_id,
            name=values["name"],
            discipline=values["discipline"],
            course_id=values.get("course_id") or None,
            status="active",
        )
    )
    ctx.db.flush()
    return record_id


def _confirm_attendance(ctx: ListContext, record_id: str, values: Any) -> None:
    """The attendance of one person completes the class's course."""
    person = _person(ctx, values)
    cohort = _mine(ctx, Cohort, record_id)
    if cohort.course_id is None:
        raise _blocked("This class counts towards no course.")
    course = _mine(ctx, Course, str(cohort.course_id))
    if not course.attendance_completes and ctx.db.scalar(
        select(Activity.id)
        .where(Activity.tenant_id == ctx.tenant_id, Activity.course_id == course.id)
        .limit(1)
    ):
        raise _blocked("This course is completed by its pass mark, not by attendance.")
    if person == UUID(str(ctx.actor.id)) and not (
        resolve(ctx.db, settings.CONFIRM_OWN, tenant_id=ctx.tenant_id)
        or is_super_administrator(ctx.db, ctx.tenant_id, person)
    ):
        raise _blocked("Somebody else confirms your own attendance.")
    if not attendance_completion.came_to(ctx.db, ctx.tenant_id, cohort.id, person):
        raise _blocked("No session of this class has them as there.")
    if not attendance_completion.confirm(
        ctx.db,
        tenant_id=ctx.tenant_id,
        cohort_id=cohort.id,
        course_id=cohort.course_id,
        person=person,
        by=UUID(ctx.actor_id),
        now=ctx.now,
    ):
        raise _blocked("Their attendance is confirmed already.")


def _close_class(ctx: ListContext, record_id: str, values: Any) -> None:
    cohort = _mine(ctx, Cohort, record_id)
    if cohort.status != "active":
        raise _blocked("The class is closed already.")
    cohort.status = "closed"


def _reopen_class(ctx: ListContext, record_id: str, values: Any) -> None:
    cohort = _mine(ctx, Cohort, record_id)
    if cohort.status != "closed":
        raise _blocked("Only a closed class is opened again.")
    cohort.status = "active"


def _add_member(ctx: ListContext, record_id: str, values: Any) -> None:
    person = _person(ctx, values)
    cohort = _mine(ctx, Cohort, record_id)
    if cohort.status != "active":
        raise _blocked("The class is closed.")
    held = ctx.db.scalar(
        select(Enrollment.status).where(
            Enrollment.tenant_id == ctx.tenant_id,
            Enrollment.cohort_id == cohort.id,
            Enrollment.person_id == person,
        )
    )
    if held == "active":
        raise _blocked("This person is in the class already.")
    if held is not None:
        _set_state(ctx, cohort.id, person, "active")
        return
    roster.ensure_admission_enrollment(
        ctx.db,
        EnsureAdmissionEnrollmentCommand(
            tenant_id=ctx.tenant_id,
            cohort_id=cohort.id,
            person_id=person,
            track_id=None,
        ),
        initial_state=AdmissionEnrollmentInitialState(
            role_in_cohort="student", status="active"
        ),
    )


def _set_state(ctx: ListContext, cohort_id: UUID, person: UUID, state: str) -> None:
    roster.set_roster_state(
        ctx.db,
        RosterStateCommand(
            tenant_id=ctx.tenant_id,
            cohort_id=cohort_id,
            person_id=person,
            state=state,
        ),
        # The right to change training classes is what was asked.
        authority=RosterAuthority(ctx.tenant_id, True),
    )


def _remove_member(ctx: ListContext, record_id: str, values: Any) -> None:
    person = _person(ctx, values)
    cohort = _mine(ctx, Cohort, record_id)
    try:
        _set_state(ctx, cohort.id, person, "dropped")
    except ParticipationNotFound as exc:
        raise _blocked("This person is not in the class.") from exc


def _members(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    rows = ctx.db.execute(
        select(Enrollment, Party.display_name)
        .join(Party, Party.id == Enrollment.person_id)
        .where(
            Enrollment.tenant_id == ctx.tenant_id,
            Enrollment.cohort_id == UUID(record_id),
        )
        .order_by(Party.display_name)
        .offset(offset)
        .limit(limit)
    ).all()
    return [Entry(str(row.id), row.created_at, name, row.status) for row, name in rows]


_MEMBERS: Final = EntriesSection(
    "members",
    T("learning.section.members", "Class list"),
    _members,
    read="learning.class.read",
)


def _new_session(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        command = CreateSessionCommand(
            tenant_id=ctx.tenant_id,
            cohort_id=UUID(str(values["cohort_id"])),
            title=values["title"],
            starts_at=values["starts_at"],
            ends_at=values.get("ends_at"),
            location=values.get("location"),
            session_type="live_class",
            promote_delivery_mode=False,
        )
        return scheduling.create_session(ctx.db, command).id
    except ValueError as exc:
        raise _blocked(str(exc)) from exc


def _cancel_session(ctx: ListContext, record_id: str, values: Any) -> None:
    row = _mine(ctx, ClassSession, record_id)
    if row.status != "scheduled":
        raise _blocked("Only a scheduled session is cancelled.")
    scheduling.cancel_session(
        ctx.db, CancelSessionCommand(tenant_id=ctx.tenant_id, session_id=row.id)
    )


def _held_session(ctx: ListContext, record_id: str) -> Any:
    row = _mine(ctx, ClassSession, record_id)
    if row.status == "cancelled":
        raise _blocked("The session was cancelled.")
    if row.starts_at > ctx.now:
        raise _blocked("The session has not started.")
    return row


def _class_of(ctx: ListContext, cohort_id: UUID) -> dict[UUID, str]:
    return dict(
        ctx.db.execute(
            select(Party.id, Party.display_name)
            .join(Enrollment, Enrollment.person_id == Party.id)
            .where(
                Enrollment.tenant_id == ctx.tenant_id,
                Enrollment.cohort_id == cohort_id,
                Enrollment.status == "active",
            )
        ).all()
    )


def _marked(ctx: ListContext, session_id: UUID) -> dict[UUID, SessionAttendance]:
    rows = ctx.db.scalars(
        select(SessionAttendance).where(
            SessionAttendance.tenant_id == ctx.tenant_id,
            SessionAttendance.session_id == session_id,
        )
    )
    return {row.person_id: row for row in rows}


def _everyone_came(ctx: ListContext, record_id: str, values: Any) -> None:
    """Whoever of the class has no mark yet is marked as there."""
    session = _held_session(ctx, record_id)
    marked = _marked(ctx, session.id)
    for person in _class_of(ctx, session.cohort_id):
        if person not in marked:
            ctx.db.add(
                SessionAttendance(
                    tenant_id=ctx.tenant_id,
                    session_id=session.id,
                    person_id=person,
                    came=True,
                )
            )
    ctx.db.flush()


def _mark_one(ctx: ListContext, record_id: str, values: Any) -> None:
    person = _person(ctx, values)
    session = _held_session(ctx, record_id)
    if person not in _class_of(ctx, session.cohort_id):
        raise _blocked("This person is not in the class.")
    came = str(values.get("came") or "").lower() in ("true", "on", "1", "yes")
    row = _marked(ctx, session.id).get(person)
    if row is None:
        ctx.db.add(
            SessionAttendance(
                tenant_id=ctx.tenant_id,
                session_id=session.id,
                person_id=person,
                came=came,
            )
        )
    else:
        row.came = came
    ctx.db.flush()
    if not came:
        attendance_completion.take_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            cohort_id=session.cohort_id,
            person=person,
            now=ctx.now,
        )


def _attendance(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    rows = ctx.db.execute(
        select(SessionAttendance, Party.display_name)
        .join(Party, Party.id == SessionAttendance.person_id)
        .where(
            SessionAttendance.tenant_id == ctx.tenant_id,
            SessionAttendance.session_id == UUID(record_id),
        )
        .order_by(Party.display_name)
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        Entry(
            str(row.id),
            row.updated_at,
            name,
            "came" if row.came else "did not come",
        )
        for row, name in rows
    ]


_ATTENDANCE: Final = EntriesSection(
    "attendance",
    T("learning.section.attendance", "Who came"),
    _attendance,
    read="learning.session.read",
)


def _does(code: str, label: str, right: str, run: Any, effect: str) -> Any:
    return action(
        code,
        T(f"learning.action.{code}", label),
        f"learning.{right}.change",
        run,
        confirm=T(f"learning.action.{code}.effect", effect),
    )


def _said(exc: ValueError) -> ConflictError:
    """The owner's own refusal, as the person who pressed Save reads it."""
    if isinstance(exc, ValidationError):
        return _blocked(str(exc.errors()[0]["msg"]).removeprefix("Value error, "))
    return _blocked(str(exc))


def _required(values: Mapping[str, Any], *names: str) -> None:
    """The boxes only the database has a first value for: the person says."""
    if missing := [n for n in names if values.get(n) in (None, "")]:
        raise FieldErrors(dict.fromkeys(missing, FIELD_ERROR_WORDS["required"]))


def _marks(values: Mapping[str, Any]) -> dict[str, float]:
    """The pass mark and the weight that were given, judged as a bank's import
    judges them."""
    found = {}
    for box, column, judge, words in (
        (
            "pass_mark",
            "pass_threshold",
            BankActivityTerms._fraction,
            "The pass mark is from 0 to 1.",
        ),
        (
            "grade_weight",
            "weight",
            BankActivityTerms._positive,
            "The weight is more than 0.",
        ),
    ):
        if values.get(box) in (None, ""):
            continue
        try:
            found[column] = float(values[box])
            judge(found[column])
        except ValueError:
            raise _blocked(words) from None
    return found


def _course(ctx: ListContext, chosen: Any) -> UUID:
    course = references.get_course(
        ctx.db, tenant_id=ctx.tenant_id, course_id=UUID(str(chosen))
    )
    if course is None:
        raise _blocked("Choose a course.")
    return course.id


def new_activity(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    asked = {one.name for one in ACTIVITY_ASKS}
    given = {k: v for k, v in values.items() if k not in asked and v is not None}
    _required(given, "assessment_mode")
    given.update(_marks(values))
    course_id = _course(ctx, values["course"])
    try:
        return references.create_activity_identity(
            ctx.db,
            references.ActivityCreate(
                tenant_id=ctx.tenant_id, course_id=course_id, **given
            ),
        )
    except ValueError as exc:
        raise _said(exc) from exc


def change_activity(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """Only what the form gives is written; a bank and its pinned version are
    never among it."""
    try:
        references.patch_activity(
            ctx.db,
            references.ActivityPatch(
                id=UUID(str(record_id)), tenant_id=ctx.tenant_id, **values
            ),
        )
    except ValueError as exc:
        raise _said(exc) from exc


def set_marks(ctx: ListContext, record_id: str, values: Any) -> None:
    """The pass mark and the weight; a box left empty stays as it is."""
    if given := _marks(values):
        change_activity(ctx, record_id, given)
    ctx.db.flush()


def _mark_fields(required: bool) -> tuple[ActionField, ...]:
    return (
        ActionField(
            "pass_mark",
            T("learning.field.pass_mark", "Pass mark, from 0 to 1"),
            "number",
            required=required,
            value_type="decimal",
            min_value=0,
            max_value=1,
        ),
        ActionField(
            "grade_weight",
            T("learning.field.grade_weight", "Weight in the course grade"),
            "number",
            required=required,
            value_type="decimal",
            min_value=0,
        ),
    )


MARKS: Final = action(
    "set_marks",
    T("learning.action.set_marks", "Pass mark and weight"),
    "learning.activity.change",
    set_marks,
    ask=_mark_fields(False),
)


def new_track(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A class's new track with its first course, which is thereby on offer to
    the class."""
    _required(values, "gating_mode")
    course_id = _course(ctx, values["course"])
    ticked = str(values.get("pacing_default_open") or "").lower()
    try:
        return tracks.create_cohort_track(
            ctx.db,
            tracks.CreateTrackCommand(
                tenant_id=ctx.tenant_id,
                cohort_id=UUID(str(values["class"])),
                name=values["name"],
                course_ids=(course_id,),
                gating_mode=str(values["gating_mode"]),
                pacing_default_open=ticked in ("true", "on", "1", "yes"),
            ),
        ).id
    except ValueError as exc:
        raise _said(exc) from exc


def change_track(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, Track, record_id)
    try:
        if "name" in values:
            row.name = tracks.track_name(values["name"])
        if "gating_mode" in values:
            row.gating_mode = tracks.CreateTrackCommand.validate_gating_mode(
                str(values["gating_mode"])
            )
    except ValueError as exc:
        raise _said(exc) from exc
    ctx.db.flush()


def _track(ctx: ListContext, record_id: str) -> Any:
    row = _mine(ctx, Track, record_id)
    if row.status != "active":
        raise _blocked("This track is retired.")
    return row


def _courses_of(ctx: ListContext, track_id: UUID) -> list[Any]:
    """``(membership row, course title)`` in the order the track is read in."""
    return list(
        ctx.db.execute(
            select(TrackCourse, Course.title)
            .join(Course, Course.id == TrackCourse.course_id)
            .where(
                TrackCourse.tenant_id == ctx.tenant_id,
                Course.tenant_id == ctx.tenant_id,
                TrackCourse.track_id == track_id,
            )
            .order_by(TrackCourse.order_index, Course.title)
        ).all()
    )


def add_track_course(ctx: ListContext, record_id: str, values: Any) -> None:
    """One more course, after the last; it is thereby on offer to the class."""
    track = _track(ctx, record_id)
    course_id = _course(ctx, values["course"])
    if course_id in {row.course_id for row, _ in _courses_of(ctx, track.id)}:
        raise _blocked("The track holds this course already.")
    ticked = str(values.get("pacing_default_open") or "").lower()
    try:
        tracks.add_courses_to_cohort_track(
            ctx.db,
            tracks.AddTrackCoursesCommand(
                tenant_id=ctx.tenant_id,
                cohort_id=UUID(str(values["class"])),
                track_id=track.id,
                course_ids=(course_id,),
                pacing_default_open=ticked in ("true", "on", "1", "yes"),
            ),
        )
    except ValueError as exc:
        raise _said(exc) from exc


def move_track_course(ctx: ListContext, record_id: str, values: Any) -> None:
    """One course to another place; the others keep their order."""
    track = _track(ctx, record_id)
    course_id = _course(ctx, values["course"])
    order = [row.course_id for row, _ in _courses_of(ctx, track.id)]
    if course_id not in order:
        raise _blocked("The track doesn't hold this course.")
    place = int(values["place"])
    if not 1 <= place <= len(order):
        raise _blocked(f"The place is from 1 to {len(order)}.")
    order.remove(course_id)
    order.insert(place - 1, course_id)
    try:
        tracks.reorder_track_courses(
            ctx.db,
            tracks.ReorderTrackCoursesCommand(
                tenant_id=ctx.tenant_id,
                track_id=track.id,
                ordered_course_ids=tuple(order),
            ),
        )
    except ValueError as exc:
        raise _said(exc) from exc


def _track_course_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    found = _courses_of(ctx, UUID(record_id))
    return [
        Entry(str(row.id), row.created_at, "", f"{place}. {title}")
        for place, (row, title) in enumerate(found, start=1)
    ][offset : offset + limit]


TRACK_COURSES: Final = EntriesSection(
    "courses",
    T("learning.section.track_courses", "Courses, in order"),
    _track_course_entries,
    read="learning.track.read",
)

_A_COURSE: Final = ActionField(
    "course",
    T("learning.field.course", "Course"),
    "record",
    required=True,
    record="learning_course",
)

TRACK_ACTIONS: Final = (
    action(
        "add_course",
        T("learning.action.add_course", "Add a course"),
        "learning.track.change",
        add_track_course,
        ask=(
            ActionField(
                "class",
                T("learning.field.class", "Training class"),
                "record",
                required=True,
                record="learning_class",
            ),
            _A_COURSE,
            ActionField(
                "pacing_default_open",
                T("learning.field.pacing_default_open", "Lessons open from the start"),
                "checkbox",
            ),
        ),
    ),
    action(
        "move_course",
        T("learning.action.move_course", "Move a course"),
        "learning.track.change",
        move_track_course,
        ask=(
            _A_COURSE,
            ActionField(
                "place",
                T("learning.field.place", "New place in the order"),
                "number",
                required=True,
                value_type="integer",
                min_value=1,
            ),
        ),
    ),
)


#: What New asks besides the record's own fields.
ACTIVITY_ASKS: Final = (
    ActionField(
        "course",
        T("learning.field.course", "Course"),
        "record",
        required=True,
        record="learning_course",
    ),
    *_mark_fields(True),
)
TRACK_ASKS: Final = (
    ActionField(
        "class",
        T("learning.field.class", "Training class"),
        "record",
        required=True,
        record="learning_class",
    ),
    ActionField(
        "course",
        T("learning.field.first_course", "First course"),
        "record",
        required=True,
        record="learning_course",
    ),
    ActionField(
        "pacing_default_open",
        T("learning.field.pacing_default_open", "Lessons open from the start"),
        "checkbox",
    ),
)


RESOURCES: Final[tuple[Resource, ...]] = (
    resource(
        Course,
        create=_new_course,
        computed=(computed("skill_name", "Skill earned", _skill_names),),
        actions=(
            action(
                "skill",
                T("learning.action.skill", "Set the skill earned"),
                "learning.course.change",
                _set_skill,
                ask=(
                    ActionField(
                        "skill",
                        T("learning.field.skill", "Skill"),
                        "select",
                        options=_skills,
                    ),
                ),
            ),
            _does("publish", "Publish", "course", _publish, "Learners can see it."),
            _does(
                "unpublish",
                "Withdraw",
                "course",
                _unpublish,
                "Learners no longer see it.",
            ),
            action(
                "certificate",
                T("learning.action.certificate", "Issue certificate"),
                "learning.certificate.change",
                _certificate,
                ask=(_PERSON,),
            ),
        ),
    ),
    resource(
        Cohort,
        create=_new_class,
        sections=(_MEMBERS,),
        actions=(
            action(
                "add_member",
                T("learning.action.add_member", "Add to class"),
                "learning.class.change",
                _add_member,
                ask=(_PERSON,),
            ),
            action(
                "remove_member",
                T("learning.action.remove_member", "Remove from class"),
                "learning.class.change",
                _remove_member,
                ask=(_PERSON,),
            ),
            action(
                "confirm_attendance",
                T("learning.action.confirm_attendance", "Confirm attendance"),
                "learning.class.change",
                _confirm_attendance,
                ask=(_PERSON,),
            ),
            _does("close", "Close", "class", _close_class, "Nobody more joins."),
            _does("reopen", "Open again", "class", _reopen_class, "People can join."),
        ),
    ),
    resource(
        Chapter,
        create=_new_lesson,
        change=_change_lesson,
        actions=(
            _does(
                "remove",
                "Remove lesson",
                "lesson",
                _remove_lesson,
                "The lesson goes to the recycle bin, with its files.",
            ),
        ),
    ),
    resource(
        ClassSession,
        create=_new_session,
        changes=False,
        sections=(_ATTENDANCE,),
        actions=(
            _does(
                "everyone_came",
                "Everyone came",
                "session",
                _everyone_came,
                "Everybody in the class without a mark is marked as there.",
            ),
            action(
                "mark",
                T("learning.action.mark", "Mark one person"),
                "learning.session.change",
                _mark_one,
                ask=(
                    _PERSON,
                    ActionField("came", T("learning.field.came", "Came"), "checkbox"),
                ),
            ),
            _does(
                "cancel",
                "Cancel",
                "session",
                _cancel_session,
                "The session does not take place.",
            ),
        ),
    ),
    resource(
        Certificate,
        changes=False,
        computed=(computed("person_name", "Held by", _named(Certificate)),),
        actions=(
            action(
                "end_validity",
                T("learning.action.end_validity", "End validity"),
                "learning.certificate.change",
                _end_validity,
                ask=(
                    ActionField(
                        "end_day",
                        T("learning.field.end_day", "Valid until"),
                        "date",
                        required=True,
                    ),
                ),
            ),
        ),
    ),
)

__all__ = ["RESOURCES"]
