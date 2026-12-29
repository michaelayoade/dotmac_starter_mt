"""Installable-module declaration for the staff: the employment directory,
contracts, leave and attendance."""

from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.automation_port import RuleExample, offer_example
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ContributionError,
    ExtensionPoint,
    Partner,
    active_contributions,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionField, FilterSpec, ListContext, TabSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, ModulePlane, OpenWork
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    COMPANY_CALENDAR_V1,
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import Step, actions_of, names_of
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry, EntryLink
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
    Total,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.waiting import TEAM_POINT, WORK_POINT
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    StaticPackage,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import audit_words
from sqlalchemy.orm import object_session

from dotmac_people import (
    birth_dates,
    coming_up,
    competencies,
    employed,
    empty_posts,
    encash,
    events,
    falls,
    final_papers,
    grievance,
    grievance_notices,
    handbook,
    handover,
    handover_own,
    headcount,
    job_roles,
    leave_steps,
    link_tries,
    mailbox,
    notices,
    number_changes,
    own_details,
    own_work,
    planning,
    recruitment,
    recruitment_public,
    reporting_line,
    staff_dates,
    staff_forms,
    staff_share,
    staff_standing,
    web,
    work,
    work_places,
)
from dotmac_people.calendar_entries import CALENDAR_LEAVE
from dotmac_people.contracts import PeopleError
from dotmac_people.department_heads import HEADS
from dotmac_people.employed_on import EmployedOn, StaffById
from dotmac_people.leave_plan import SURFACE as LEAVE_SURFACE
from dotmac_people.leaving import (
    ADDRESS_RECORDED,
    AWAY_WORK,
    COURSES,
    FINAL_PAY_ROADS,
    HIRED_HERE,
    HOURLY_WORK,
    LEAVE_ROADS,
    LEAVER_DUES,
    LEAVER_ROADS,
    LETTERS,
    MY_LISTS,
    NEW_PERSON,
    PAID_ROADS,
    ROTA_ROADS,
    SIGN_IN_ROADS,
    STAFF_LISTS,
    STEP_PAPERS,
    AddressRecorded,
    AwayWork,
    CoursesDone,
    FinalPayRoad,
    HiredHere,
    HourlyWork,
    LeaverDues,
    LeaveRoad,
    LeaverRoad,
    Letters,
    MyList,
    NewStaffPerson,
    PaidRoad,
    RotaRoad,
    SignInRoad,
    StaffList,
    StepPapers,
)
from dotmac_people.left import left_for_good
from dotmac_people.mail_contract import CONTRACTS as _MAIL
from dotmac_people.models import (
    TENANT_TABLES,
    Department,
    Designation,
    Employee,
    EmploymentType,
    Position,
    PositionAssignment,
)
from dotmac_people.open_access import OPEN_ACCESS
from dotmac_people.records import (
    NEW_MODELS,
    AbsenceProposal,
    AttendanceCorrection,
    CompanyEvent,
    Dependant,
    DisciplineCase,
    EmployeePrivate,
    EmploymentContract,
    EventInvitation,
    Grievance,
    HandbookAcknowledgement,
    HandbookDocument,
    Interview,
    Interviewer,
    JobApplication,
    JobDescriptionRead,
    JobOffer,
    JobOpening,
    JobRole,
    LeaveEncashment,
    LeaveRequest,
    LeaveStatus,
    LeavingNotice,
    NumberChange,
    OpeningRecruiter,
    RequiredCourse,
    RoleConfirmation,
    RotaSwap,
    StaffChange,
    Suspension,
)
from dotmac_people.service import HIRED, LEFT
from dotmac_people.settings import (
    ARRIVAL_DISTANCE,
    ASK_LOCATION,
    CASE_ANSWER_DAYS,
    COLLEAGUES_SEE_AWAY,
    COMPANY_MAIL_DOMAINS,
    DATE_DAYS,
    DOMAIN,
    ENCASH_DAYS_A_YEAR,
    ENCASH_DAYS_KEPT,
    EVENT_REMINDER_DAYS,
    FINAL_PAPERS_ADDRESS,
    FINAL_PAPERS_BY_LINK,
    GREETING_LATE_DAYS,
    GRIEVANCE_MATTERS,
    HANDBOOK_DAYS,
    HOURS_COUNT,
    LEAVE_AFTER_MONTHS,
    MAIL_PAYSLIPS,
    NIGHT_HOURS,
    PAYSLIP_LINK_TRIES,
    PROPOSE_ABSENCES,
    RECRUITING,
    RECRUITMENT_FILE_MB,
    RECRUITMENT_KEPT_DAYS,
    RECRUITMENT_LINK,
    RECRUITMENT_OFFER_DAYS,
    RECRUITMENT_PER_ADDRESS,
    RECRUITMENT_PER_DAY,
    RECRUITMENT_PER_VISITOR,
    RECRUITMENT_PUBLIC,
    ROLES_BEFORE_START,
    SECOND_PERSON_OWN,
    SEE_AWAY,
    STAFF_SHARE_LEFT_DAYS,
    TELL_HANDOVER,
    TELL_LEAVE,
    TELL_NOTICE,
    TRAINING_LEVEL,
    TRAINING_SKILLS,
    WAIT_FOR_RETURN,
)
from dotmac_people.still_here import is_gone
from dotmac_people.work_team import TEAM

_TITLE = LocalizedText("people.settings", "Leave")
_GROUP = LocalizedText("people.settings.group", "Staff")
_SECTION = LocalizedText("people.settings.leave", "Leave")
_ME = LocalizedText("people.page.me", "My work")
_DECIDE = LocalizedText("people.page.decide", "To decide")
_HANDOVER = LocalizedText("people.list.handover", "To hand over")

_AUDIT = {
    own_work.AUDIT_OWN: "Decided by themselves",
    own_work.AUDIT_OWN_LETTER: "Case letter made by themselves",
    work.AUDIT_ASKED: "Leave asked for",
    work.AUDIT_MOVED: "Leave days changed",
    work.AUDIT_CORRECTION: "Attendance correction",
    work.AUDIT_ENDED: "Employment ended",
    work.AUDIT_RETURN: "Return to work ordered or taken back",
    staff_dates.AUDIT_SKIPPED: "Late greeting not sent",
    work.AUDIT_NOTICE: "Notice",
    work.AUDIT_SUSPENDED: "Suspension",
    work.AUDIT_ACCESS_ENDED: "Access closed after leaving",
    "people.work_mailbox.asked": "Work mailbox asked for",
    "people.work_mailbox.address_chosen": "Another mailbox address chosen",
    "people.work_mailbox.made": "Work mailbox made",
    "people.work_mailbox.link_sent": "Mailbox password link sent",
    "people.work_mailbox.link_again": "Mailbox password link asked again",
    "people.work_mailbox.password_asked": "Mailbox password chosen",
    "people.work_mailbox.password_set": "Mailbox password set",
    "people.work_mailbox.password_refused": "Mailbox password not taken",
    "people.work_mailbox.password_unsure": "Mailbox password perhaps set",
    "people.work_mailbox.close_asked": "Mailbox to be closed",
    "people.work_mailbox.closed": "Mailbox closed",
    "people.work_mailbox.not_closed": "Mailbox not closed",
    "people.work_mailbox.open_again": "Mailbox opened again",
}


def _nav(code: str, name: str, order: int, *rights: str) -> WebNavItem:
    return WebNavItem(
        code=code,
        region="primary",
        label=None,
        route_name=name,
        order=order,
        required_any_permissions=rights,
    )


def _admin(
    code: str,
    description: str,
    *,
    sensitive: bool = False,
    opens: tuple[str, ...] = (),
) -> PermissionSpec:
    return PermissionSpec(
        code, description, default_roles=("admin",), sensitive=sensitive, opens=opens
    )


def _nobody(code: str, description: str) -> PermissionSpec:
    """Held by no role until an administrator makes one of this name, or gives
    the right by name. A sensitive right opens nothing: give each."""
    return PermissionSpec(code, description, default_roles=(code,), sensitive=True)


_PERMISSIONS = (
    PermissionSpec(
        SEE_AWAY,
        "See who is away: names and days, where the company shows them.",
        default_roles=("admin", "staff"),
    ),
    _admin(web.END, "End somebody's employment.", sensitive=True),
    _admin(web.GRANT, "Give and correct leave days.", sensitive=True),
    _admin(
        web.APPROVE_LEAVE,
        "Decide the leave of people who report to you.",
        opens=("people.leave.read",),
    ),
    _admin(
        web.DECIDE_LEAVE,
        "Decide anyone's leave. Approving needs the right to approve as well.",
        sensitive=True,
    ),
    _admin(
        web.APPROVE_ATTENDANCE,
        "Decide attendance corrections of people who report to you.",
    ),
    _admin(web.DECIDE_ATTENDANCE, "Decide anyone's attendance corrections."),
    _admin("people.leaving_notice.read", "See notices of leaving."),
    _admin("people.leaving_notice.change", "Give and take back notice."),
    _nobody("people.private.read", "See private staff details."),
    _nobody("people.private.change", "Change private staff details."),
    _nobody("people.private.show", "Show tax, pension and identity numbers."),
    _nobody("people.medical.show", "Show medical notes."),
    # Not sensitive, because a key carries no sensitive right (D-857). Each
    # starts with no role (its only start is its own name) and the standard pack
    # lists both under `nobody`. They are not shut off beyond that: a Super
    # administrator has them like every right, and can give them to a role.
    PermissionSpec(
        staff_share.READ_SCOPE,
        "A key another application reads the staff with: name, standing, days.",
        default_roles=(staff_share.READ_SCOPE,),
    ),
    PermissionSpec(
        staff_share.CONTACT_SCOPE,
        "That key also reads work e-mail addresses.",
        default_roles=(staff_share.CONTACT_SCOPE,),
    ),
    _nobody("people.dependant.read", "See dependants and emergency contacts."),
    _nobody("people.dependant.change", "Change dependants and emergency contacts."),
    _nobody("people.final_papers.change", "Set up sending leavers their papers."),
    _admin(
        "people.payslip_link.open",
        "Open a payslip link again after too many wrong tries.",
        sensitive=True,
    ),
    _admin(coming_up.READ, "See whose birthday or anniversary is near."),
    _admin(
        "people.last_day.read",
        "See the last working day of staff and the day they come back.",
    ),
    _nobody("people.suspension.read", "See suspensions."),
    _nobody("people.suspension.change", "Suspend staff, with or without pay."),
    *(
        _nobody(f"people.{kind}.{verb}", f"{words}: {verb}.")
        for kind, words in (
            ("hour_rate", "Hour rates"),
            ("staff_change", "Dated staff changes"),
            ("absence_proposal", "Proposed absences"),
            ("rota_pattern", "Shift patterns"),
            ("rota_shift", "Rota shifts"),
            ("rota_swap", "Shift swaps"),
            ("handbook_document", "Handbook documents"),
            ("handbook_acknowledgement", "Handbook reading"),
            ("discipline_case", "Discipline cases"),
            ("grievance", "Grievances"),
        )
        for verb in ("read", "change")
    ),
    _nobody("people.absence_proposal.decide", "Confirm or dismiss proposed absences."),
    _nobody("people.rota_shift.publish", "Publish and cancel rota shifts."),
    _nobody("people.rota_swap.decide", "Decide shift swaps."),
    _nobody("people.handbook_document.publish", "Publish handbook documents."),
    _nobody(
        "people.discipline_case.decide", "Open, decide and close discipline cases."
    ),
    # the person's own road needs no right; the step refuses anybody else
    _nobody("people.discipline_case.answer", "Answer a case about oneself."),
    _nobody(
        "people.grievance.handle",
        "Handle grievances: read, take, decide and close those given to them.",
    ),
    # the writer's own road needs no right; each step refuses anybody else
    _nobody("people.grievance.answer", "Write, send and take back one's own."),
    _nobody("people.event_invitation.answer", "Answer one's own invitation."),
    _admin("people.company_event.read", "See company events."),
    _admin("people.company_event.change", "Make, invite to and call off events."),
    _admin("people.event_invitation.read", "See who was invited and their answers."),
    _admin("people.event_invitation.change", "Correct invitations."),
    _admin("people.job_description.read", "Job descriptions: read."),
    _admin("people.job_description.change", "Job descriptions: change."),
    _admin("people.job_description_read.read", "Who has read a job description: read."),
    _admin(
        "people.job_description_read.change",
        "Who has read a job description: change.",
    ),
    _admin("people.competency.read", "Competencies: read."),
    _admin("people.competency.change", "Competencies: change."),
    _admin("people.role_competency.read", "Competencies of job titles: read."),
    _admin("people.role_competency.change", "Competencies of job titles: change."),
    _admin("people.person_competency.read", "Competencies of staff: read."),
    _admin("people.person_competency.change", "Competencies of staff: change."),
    _admin("people.job_description.publish", "Publish job descriptions."),
    _admin("people.job_opening.read", "See job openings of one's own openings."),
    _admin("people.job_opening.change", "Keep job openings of one's own openings."),
    _admin("people.opening_recruiter.read", "See who recruits of one's own openings."),
    _admin(
        "people.opening_recruiter.change", "Keep who recruits of one's own openings."
    ),
    PermissionSpec(
        "people.job_application.read",
        "See applications of one's own openings.",
        default_roles=("admin", "staff"),
    ),
    _admin("people.job_application.change", "Keep applications of one's own openings."),
    PermissionSpec(
        "people.interview.read",
        "See interviews of one's own openings.",
        default_roles=("admin", "staff"),
    ),
    _admin("people.interview.change", "Keep interviews of one's own openings."),
    PermissionSpec(
        "people.interviewer.read",
        "See interviewers of one's own openings.",
        default_roles=("admin", "staff"),
    ),
    _admin("people.interviewer.change", "Keep interviewers of one's own openings."),
    PermissionSpec(
        "people.interviewer.note",
        "Write one's note of an interview.",
        default_roles=("admin", "staff"),
    ),
    _admin("people.job_offer.read", "See offers of one's own openings."),
    _admin("people.job_opening.publish", "Put an opening on the public page."),
    _admin("people.role_confirmation.read", "See roles confirmed ahead."),
    _admin("people.role_confirmation.change", "Keep roles confirmed ahead."),
    _admin("people.number_change.read", "See changes of private numbers that wait."),
    _admin("people.number_change.change", "Keep changes of private numbers."),
    _admin("people.number_change.decide", "Agree or refuse a change of a number."),
    _admin("people.job_role.read", "See which roles go with a job title."),
    _admin("people.job_role.change", "Say which roles go with a job title."),
    _admin("people.job_offer.change", "Keep offers of one's own openings."),
    _nobody("people.recruitment.read_all", "See every opening and applicant."),
    _admin("people.leave_encashment.read", "See leave asked to be paid."),
    _admin("people.leave_encashment.change", "Ask for leave to be paid, and cancel."),
    _admin(
        "people.leave_encashment.approve",
        "Approve leave to be paid.",
        sensitive=True,
    ),
    _admin("people.work_place.read", "See work places."),
    _admin("people.work_place.change", "Keep the work places and their points."),
    _nobody(
        "people.discipline_case.read_unopened_own",
        "See a discipline case about oneself before it is opened.",
    ),
)


def _close_sign_in(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    try:
        work.close_sign_in(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            employee_id=UUID(str(record_id)),
        )
    except work.Refused as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def _invitable(ctx: ListContext) -> bool:
    return any(road.invite for road in active_contributions(SIGN_IN_ROADS))


def _invite(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    employee = ctx.db.get(Employee, UUID(str(record_id)))
    if (
        employee is None
        or employee.tenant_id != ctx.tenant_id
        or is_gone(ctx.db, employee)
    ):
        raise ConflictError("They are not on the staff.", code="blocked")
    road = next((r for r in active_contributions(SIGN_IN_ROADS) if r.invite), None)
    if road is None or road.invite is None:
        raise ConflictError("No sign-in is composed.", code="blocked")
    road.invite(ctx, employee.party_id, str(values["invite_to"]))


def _can_confirm(ctx: ListContext) -> bool:
    return any(
        getattr(way, "confirm", None) for way in active_contributions(NEW_PERSON)
    )


def _work_email(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    employee = ctx.db.get(Employee, UUID(str(record_id)))
    way = next(
        (w for w in active_contributions(NEW_PERSON) if getattr(w, "confirm", None)),
        None,
    )
    if (
        employee is None
        or employee.tenant_id != ctx.tenant_id
        or is_gone(ctx.db, employee)
        or way is None
    ):
        raise ConflictError("They are not on the staff.", code="blocked")
    try:
        way.confirm(ctx, employee.party_id, str(values["work_address"]))
    except PeopleError as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    for told in active_contributions(ADDRESS_RECORDED):
        told.heard(ctx, employee.id)  # type: ignore[attr-defined]


def _mails_payslips(ctx: ListContext) -> bool:
    return bool(resolve(ctx.db, MAIL_PAYSLIPS, tenant_id=ctx.tenant_id))


def _open_payslip_link(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    employee = ctx.db.get(Employee, UUID(str(record_id)), with_for_update=True)
    if (
        employee is None
        or employee.tenant_id != ctx.tenant_id
        or is_gone(ctx.db, employee)
    ):
        raise ConflictError("They are not on the staff.", code="blocked")
    if not link_tries.shut(ctx.db, ctx.tenant_id, employee):
        raise ConflictError("Their payslip link is not shut.", code="blocked")
    employee.payslip_link_forgiven = link_tries.wrong_tries(
        ctx.db, ctx.tenant_id, employee.id
    )
    ctx.db.flush()
    for told in active_contributions(ADDRESS_RECORDED):
        told.heard(ctx, employee.id)  # type: ignore[attr-defined]


def _final_pay(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    roads = active_contributions(FINAL_PAY_ROADS)
    if not roads:
        raise ConflictError("No payroll is composed.", code="blocked")
    roads[0].make(  # type: ignore[attr-defined]
        ctx.db, ctx.tenant_id, UUID(ctx.actor_id), UUID(str(record_id))
    )


def _letter_templates(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        row
        for source in active_contributions(LETTERS)
        for row in source.templates(ctx)  # type: ignore[attr-defined]
    ]


def _make_letter(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    sources = active_contributions(LETTERS)
    if not sources:
        raise ConflictError("No letters are composed.", code="blocked")
    sources[0].make(ctx, UUID(str(record_id)), str(values["template"]))  # type: ignore[attr-defined]


def _letters(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    found = [
        row
        for source in active_contributions(LETTERS)
        for row in source.issued(ctx.db, ctx.tenant_id, employee.id)  # type: ignore[attr-defined]
    ]
    return [
        Entry(
            str(document),
            when,
            "",
            words,
            link=EntryLink(
                route="document_rendering:staff:issued_file",
                params={"document_id": str(document)},
                read="document_rendering.letters.write",
            ),
        )
        for document, words, when in found[offset : offset + limit]
    ]


def _step_papers(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """The papers of their joining and leaving steps, for who may open them."""
    if not ctx.can("people.private.read"):
        return []
    found = [
        row
        for source in active_contributions(STEP_PAPERS)
        for row in source.listed(  # type: ignore[attr-defined]
            ctx.db, ctx.tenant_id, UUID(record_id)
        )
    ]
    return [
        Entry(
            str(file_id),
            when,
            "",
            f"{step}: {name}",
            link=EntryLink(
                route="files:staff:download",
                params={
                    "record_type": record_type,
                    "record_id": str(holder),
                    "file_id": str(file_id),
                },
                read="people.private.read",
            ),
        )
        for record_type, holder, file_id, step, name, when in found[
            offset : offset + limit
        ]
    ]


def _case_templates(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        row
        for source in active_contributions(LETTERS)
        for row in source.case_templates(ctx)  # type: ignore[attr-defined]
    ]


def _make_case_letter(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    sources = active_contributions(LETTERS)
    if not sources:
        raise ConflictError("No letters are composed.", code="blocked")
    why = str(values.get("why") or "")
    sources[0].case_make(ctx, UUID(str(record_id)), str(values["template"]), why)  # type: ignore[attr-defined]


def _case_letters(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    found = [
        row
        for source in active_contributions(LETTERS)
        for row in source.case_issued(  # type: ignore[attr-defined]
            ctx.db, ctx.tenant_id, UUID(record_id)
        )
    ]
    return [
        Entry(
            str(document),
            when,
            "",
            words,
            link=EntryLink(
                route="document_rendering:staff:issued_file",
                params={"document_id": str(document)},
                read="people.discipline_case.read",
            ),
        )
        for document, words, when in found[offset : offset + limit]
    ]


_CASE_LETTER = action(
    "make_letter",
    T("people.action.make_letter", "Make letter"),
    "people.discipline_case.decide",
    _make_case_letter,
    needs_module="people_letters",
    ask=(
        ActionField(
            "template",
            T("people.field.letter", "Letter"),
            "select",
            required=True,
            options=_case_templates,
        ),
        ActionField(
            "why",
            T("people.field.letter_why", "Reason, if it is about you"),
            "textarea",
        ),
    ),
)

_CASE_LETTERS = EntriesSection(
    "letters",
    T("people.section.letters", "Letters"),
    _case_letters,
    read="people.discipline_case.read",
    needs_module="people_letters",
)


def _owing(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    if employee.date_of_leaving is None:
        return []
    said = [
        line
        for source in active_contributions(LEAVER_DUES)
        for line in source.owing(  # type: ignore[attr-defined]
            ctx, employee.party_id
        )
    ]
    return [
        Entry(str(number), ctx.now, "", line)
        for number, line in enumerate(said[offset : offset + limit], offset)
    ]


def _owed_roads() -> list[Any]:
    try:
        roads: Any = active_contributions(FINAL_PAY_ROADS)
    except ContributionError:  # nothing composed
        return []
    return [road for road in roads if road.owed is not None]


def _owed_to(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list:
    """Due to somebody who has left, beside what they still owe."""
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    said = [
        line
        for road in _owed_roads()
        if ctx.can(road.owed_right)
        for line in road.owed(ctx.db, ctx.tenant_id, employee.party_id)
    ]
    return [
        Entry(str(number), ctx.now, "", line)
        for number, line in enumerate(said[offset : offset + limit], offset)
    ]


def _staff_rights() -> set[str]:
    """What the staff record's page asks beside its own rights: without them a
    giver's lines would be hidden from everybody."""
    given = {
        right
        for point in (LEAVER_DUES, own_details.DETAILS_MISSING, FINAL_PAY_ROADS)
        for entry in active_contributions(point)
        for right in entry.asks_rights  # type: ignore[attr-defined]
    }
    owed = {road.owed_right for road in _owed_roads()}
    return (
        birth_dates.asks_rights()
        | staff_forms.name_rights()
        | given
        | owed
        # handing over a leaver's tickets is ticketing's own command
        | set(rights_where_installed("ticketing.work", "ticketing.administer")())
    )


def _still_to_give(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    said = own_details.section_lines(ctx, record_id)
    return [
        Entry(str(number), ctx.now, "", line)
        for number, line in enumerate(said[offset : offset + limit], offset)
    ]


#: A right of its own, apart from the right to suspend.
_PAPERS_PAGE = T("people.settings.final_papers", "Leavers' papers by link")

_DECIDING_PAGE = T("people.settings.deciding", "Deciding your own")
_DATES_PAGE = T("people.settings.dates", "Staff dates and reminders")
_RETURN_PAGE = T("people.settings.return", "Staff numbers for returns")
_TRAINING_PAGE = T("people.settings.training", "Training and skills")
_RECRUITING_PAGE = T("people.settings.recruiting", "Recruiting")

_EMPLOYEE_ACTIONS = (
    action(
        "work_email",
        T("people.action.work_email", "Confirm work e-mail"),
        "people.employee.change",
        _work_email,
        ask=(
            ActionField(
                "work_address",
                T("people.field.work_address", "Work e-mail"),
                "email",
                required=True,
            ),
        ),
        when=_can_confirm,
    ),
    action(
        "open_payslip_link",
        T("people.action.open_payslip_link", "Open the payslip link again"),
        "people.payslip_link.open",
        _open_payslip_link,
        confirm=T(
            "people.action.open_payslip_link.effect",
            "The wrong tries are forgiven and a new link is sent.",
        ),
        when=_mails_payslips,
    ),
    action(
        "invite",
        T("people.action.invite", "Invite to sign in"),
        "access_admin.users.manage",
        _invite,
        ask=(
            ActionField(
                "invite_to",
                T("people.field.invite_to", "Send the invitation to"),
                "email",
                required=True,
            ),
        ),
        when=_invitable,
        # it gives the Staff role and a sign-in: the presser's own code
        confirm_self=True,
    ),
    action(
        "close_sign_in",
        T("people.action.close_sign_in", "Close sign-in"),
        "access_admin.users.manage",
        _close_sign_in,
        confirm=T("people.action.close_sign_in.effect", "Their sign-in is closed."),
    ),
    action(
        "final_pay",
        T("people.action.final_pay", "Make final pay"),
        "payroll.run.propose",
        _final_pay,
        needs_module="payroll",
        confirm=T(
            "people.action.final_pay.effect",
            "A draft pay run for this person is made.",
        ),
    ),
    action(
        "make_letter",
        T("people.action.make_letter", "Make letter"),
        "document_rendering.letters.write",
        _make_letter,
        needs_module="people_letters",
        ask=(
            ActionField(
                "template",
                T("people.field.letter", "Letter"),
                "select",
                required=True,
                options=_letter_templates,
            ),
        ),
    ),
)

_LETTERS = EntriesSection(
    "letters",
    T("people.section.letters", "Letters"),
    _letters,
    read="document_rendering.letters.write",
    needs_module="people_letters",
)

_STEP_PAPERS = EntriesSection(
    "step_papers",
    T("people.section.step_papers", "Papers of joining and leaving"),
    _step_papers,
    read="people.private.read",
    needs_module="people_lists",
)

_STILL_TO_GIVE = EntriesSection(
    "still_to_give",
    T("people.section.still_to_give", "Still to give"),
    _still_to_give,
    read="people.employee.change",
)

_OWING = EntriesSection(
    "owing",
    T("people.section.owing", "Still owed"),
    _owing,
    read="people.employee.end",
)

_OWED_TO = EntriesSection(
    "owed_after_leaving",
    T("people.section.owed_after_leaving", "Owed after leaving"),
    _owed_to,
    read="people.employee.end",
    needs_module="payroll",
)


def _paid_section(model: Any, days: Any) -> EntriesSection:
    """On the record that changes days: what pay of them was made already."""

    def load(
        ctx: ListContext, record_id: str, *, limit: int, offset: int
    ) -> list[Entry]:
        row = ctx.db.get(model, UUID(record_id))
        if offset or row is None or row.tenant_id != ctx.tenant_id:
            return []
        employee = ctx.db.get(Employee, row.employee_id)
        if employee is None:
            return []
        first, last, decided = days(row)
        said = [
            road.words(  # type: ignore[attr-defined]
                ctx.db, ctx.tenant_id, employee.party_id, first, last, decided
            )
            for road in active_contributions(PAID_ROADS)
        ]
        return [
            Entry(str(number), ctx.now, "", line)
            for number, line in enumerate(said)
            if line
        ]

    return EntriesSection(
        "paid",
        T("people.section.paid_already", "Pay already made"),
        load,
        needs_module="payroll",
    )


def _leave_days(row: Any) -> tuple[Any, Any, bool]:
    return row.from_day, row.until_day, row.status != LeaveStatus.SUBMITTED


def _suspension_days(row: Any) -> tuple[Any, Any, bool]:
    # lifted: the days it no longer holds are the ones that changed
    last = row.until_day or work.day_of(object_session(row), row.tenant_id)
    return row.from_day, max(last, row.lifted_on or last), True


_STEPS = (
    *planning.STEPS,
    (LeaveRequest, leave_steps.STEPS),
    *recruitment.STEPS,
    (LeaveEncashment, encash.STEPS),
    (NumberChange, number_changes.STEPS),
    (
        Grievance,
        {
            code: Step(rule=planning._rule(run))
            for code, run in {**grievance.OWN_RULES, **grievance.STAFF_RULES}.items()
        },
    ),
)
_STEPPED = tuple(model for model, _ in _STEPS)
_STEP_NAMES = tuple(name for model in _STEPPED for name in names_of("people", model))
_CHANGE_ACTIONS = (
    action(
        "cancel",
        T("people.action.cancel_change", "Cancel"),
        "people.staff_change.change",
        planning.cancel_change,
        confirm=T("people.action.cancel_change.effect", "It will not be applied."),
    ),
)


def _ending(model: Any, kind: str) -> tuple[Any, ...]:
    """Ends on a day and stays; used again by taking the end away."""

    def mine(ctx: ListContext, record_id: UUID | str) -> Any:
        row = ctx.db.get(model, UUID(str(record_id)), with_for_update=True)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ConflictError("This record was not found.", code="blocked")
        return row

    def end(ctx: ListContext, record_id: str, values: Any) -> None:
        row = mine(ctx, record_id)
        if row.ended_on is not None:
            raise ConflictError("This has an end already.", code="blocked")
        row.ended_on = date.fromisoformat(str(values["end_day"]))

    def use_again(ctx: ListContext, record_id: str, values: Any) -> None:
        row = mine(ctx, record_id)
        if row.ended_on is None:
            raise ConflictError("This has not ended.", code="blocked")
        row.ended_on = None

    return (
        action(
            "end",
            T(f"people.action.end_{kind}", "End"),
            f"people.{kind}.change",
            end,
            ask=(
                ActionField(
                    "end_day",
                    T("people.field.end_day", "Last day"),
                    "date",
                    required=True,
                ),
            ),
        ),
        action(
            "use_again",
            T(f"people.action.use_{kind}_again", "Use again"),
            f"people.{kind}.change",
            use_again,
            confirm=T(f"people.action.use_{kind}_again.effect", "It counts again."),
        ),
    )


def _holding() -> Any:
    return resource(
        PositionAssignment,
        create=staff_forms.hold,
        changes=False,
        actions=staff_forms.HOLD_ACTIONS,
    )


def _resource(model: Any) -> Any:
    if model is RoleConfirmation:
        # no field is for a form: only Set up account writes one
        return resource(model, changes=False)
    if model is JobRole:
        return resource(model, create=job_roles.add, ask=job_roles.ASK)
    if model is JobOffer:
        return resource(
            model,
            create=recruitment.make_offer,
            actions=recruitment.HIRE_ACTIONS,
            # "Hire" adds somebody to the staff, and may say who is known
            asks_rights=staff_forms.name_rights,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.offers,
            barred=recruitment.not_own_offer,
        )
    if model is Interview:
        return resource(
            model,
            create=recruitment.plan,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.interviews,
            barred=recruitment.not_own_interview,
            change=recruitment.change_interview,
        )
    if model is Interviewer:
        return resource(
            model,
            create=recruitment.ask_to_interview,
            changes=False,
            actions=recruitment.NOTE_ACTIONS,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.notes,
            barred=recruitment.not_own_note,
        )
    if model is JobOpening:
        return resource(
            model,
            create=recruitment.open_one,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.openings,
            actions=recruitment_public.PUBLISH_ACTIONS,
        )
    if model is OpeningRecruiter:
        return resource(
            model,
            create=recruitment.add_recruiter,
            change=recruitment.change_recruiter,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.recruiters,
        )
    if model is JobApplication:
        return resource(
            model,
            create=recruitment.enter,
            actions=recruitment_public.LINK_ACTIONS,
            sees_all=recruitment.SEES_ALL,
            own=recruitment.applications,
            barred=recruitment.not_own_application,
            change=recruitment.change_application,
            computed=(recruitment.FILES_WARNING,),
        )
    if model is LeavingNotice:
        return resource(
            model,
            create=notices.make,
            ask=notices.ASK,
            changes=False,
            actions=notices.ACTIONS,
            sent_by=notices.from_own,
        )
    if model is PositionAssignment:
        return _holding()
    if model is LeaveRequest:
        # a manager sees and decides what is asked of them
        return resource(
            model,
            own=leave_steps.asked_of_me,
            sees_all=leave_steps.DECIDE,
            sections=(
                leave_steps.REASON,
                falls.ON_LEAVE,
                _paid_section(LeaveRequest, _leave_days),
            ),
            computed=(own_work.warning(model),),
            others_decide={
                "approve": leave_steps.own_leave,
                "refuse": leave_steps.own_leave,
            },
        )
    if model is EmployeePrivate:
        return resource(
            model,
            own_do=own_details.OWN_DO,
            own_record=own_details.own_record,
            # asked by what payroll gives there; on the own page it changes nothing
            asks_rights=rights_where_installed("payroll.pay_account.read"),
            own_secrets=number_changes.OWN_SECRETS,
        )
    if model is NumberChange:
        return resource(model, changes=False, computed=(number_changes.CHECKED,))
    if model is Dependant:
        return resource(model, actions=_ending(model, "dependant"))
    if model is RequiredCourse:
        return resource(model, actions=_ending(model, "required_course"))
    if model is Employee:
        return resource(
            model,
            create=staff_forms.hire,
            ask=staff_forms.HIRE_ASK,
            changes=False,
            actions=(
                *staff_forms.EMPLOYEE_ACTIONS,
                *_EMPLOYEE_ACTIONS,
                *work_places.ACTIONS,
                *job_roles.ACTIONS,
                birth_dates.ACTION,
                *mailbox.EMPLOYEE_ACTIONS,
            ),
            # what is kept on the record is private: as a contract's files
            file_rights=lambda db, tenant_id, record_id: ("people.private.read",),
            asks_rights=lambda: (
                _staff_rights()
                | {
                    "people.private.read",
                    "people.suspension.read",
                    "people.last_day.read",
                }
            ),
            sections=(
                _STILL_TO_GIVE,
                _STEP_PAPERS,
                competencies.ON_STAFF,
                job_roles.SECTION,
                reporting_line.SECTION,
                _OWING,
                _OWED_TO,
                _LETTERS,
                mailbox.SECTION,
            ),
            saved_filters=(coming_up.FILTER,),
            filter_words=(
                FilterSpec(
                    "coming_up",
                    T("people.filter.coming_up", "Coming up"),
                    options=(
                        ("week", T("people.filter.coming_up.week", "Within 7 days")),
                        (
                            "month",
                            T("people.filter.coming_up.month", "Within 30 days"),
                        ),
                    ),
                    kind="choice",
                    common=False,
                    permission=coming_up.READ,
                ),
            ),
            tabs=(
                TabSpec(
                    "coming_up",
                    T("people.tab.coming_up", "Coming up"),
                    {"coming_up": "month"},
                    always=False,
                ),
            ),
            computed=(
                coming_up.COLUMN,
                birth_dates.COLUMN,
                reporting_line.COLUMN,
                staff_standing.STATUS_COLUMN,
            ),
        )
    if model is Suspension:
        return resource(
            model,
            create=staff_forms.suspend,
            changes=False,
            actions=staff_forms.SUSPENSION_ACTIONS,
            sections=(
                falls.ON_SUSPENSION,
                _paid_section(Suspension, _suspension_days),
            ),
        )
    if model is LeaveEncashment:
        return resource(
            model,
            create=encash.ask,
            changes=False,
            computed=(own_work.warning(model),),
        )
    if model is StaffChange:
        return resource(
            model,
            create=planning.create_change,
            actions=_CHANGE_ACTIONS,
            computed=(own_work.warning(model),),
        )
    if model is RotaSwap:
        return resource(
            model,
            changes=False,
            computed=(own_work.warning(model, "to_employee_id"),),
            others_decide={
                "approve": planning.swap_about_me,
                "refuse": planning.swap_about_me,
            },
        )
    if model in (HandbookAcknowledgement, AbsenceProposal, JobDescriptionRead):
        return resource(model, changes=False)
    if model is CompanyEvent:
        return resource(model, changes=False, actions=events.ACTIONS)
    if model is EventInvitation:
        return resource(model, changes=False, computed=(events.REPLY_BY,))
    if model is HandbookDocument:
        return resource(model, sections=(handbook.NOT_READ,))
    if model is Grievance:
        return resource(
            model,
            barred=grievance.hidden_from,
            create=grievance.enter_for,
            change=grievance.not_by_staff,
            ask=(
                ActionField(
                    "why_entered",
                    T("people.field.why_entered", "Why you enter it for them"),
                    "textarea",
                ),
            ),
            sent_by=grievance.new_own,
            asks_rights=lambda: (grievance.HANDLE,),
            own_picks={"matter": grievance.own_matters},
            own_record=grievance.own_record,
            sections=(
                EntriesSection(
                    "given_to",
                    T("people.section.given_to", "Who can and can't read it"),
                    grievance.people_of,
                    read="people.grievance.handle",
                ),
            ),
        )
    if model is DisciplineCase:
        return resource(
            model,
            sees_all="people.discipline_case.read_unopened_own",
            own=planning.not_own_unopened,
            actions=(_CASE_LETTER,),
            sections=(_CASE_LETTERS,),
            computed=(
                own_work.warning(model),
                own_work.LETTER_COLUMN,
                planning.ANSWER_BY,
            ),
            saved_filters=(own_work.LETTER_FILTER,),
            filter_words=(
                FilterSpec(
                    "letter_by",
                    T("people.filter.letter_by", "Letter by themselves"),
                    options=(("yes", T("people.filter.letter_by.yes", "Yes")),),
                    kind="choice",
                    common=False,
                ),
            ),
            tabs=(
                TabSpec(
                    "letter_by",
                    T("people.tab.letter_by", "Letters by themselves"),
                    {"letter_by": "yes"},
                    always=False,
                ),
            ),
        )
    if model is AttendanceCorrection:
        return resource(model, computed=(own_work.warning(model),))
    if model is EmploymentContract:
        # a signed contract names the salary: its files ask this too (D-1176)
        return resource(
            model,
            file_rights=lambda db, tenant_id, record_id: ("people.private.read",),
            asks_rights=lambda: ("people.private.read",),
        )
    if model is Designation:  # switching a title off never asks about its group
        return resource(model, check=headcount.check_group, always_off=True)
    return resource(model)


_RESOURCES = tuple(
    _resource(model)
    for model in (
        Department,
        Designation,
        EmploymentType,
        Employee,
        Position,
        PositionAssignment,
        *NEW_MODELS,
    )
)

#: Ready-made reports of everyday questions.
_REPORTS = (
    ReportDefinition(
        "people.leave_by_kind",
        "Leave by kind",
        ReportShape(
            "people.leave_request",
            group_by=("leave_type_id", "status"),
            totals=(Total("days"),),
            by_date="from_day",
        ),
    ),
    ReportDefinition(
        "people.attendance_by_status",
        "Attendance",
        ReportShape("people.attendance_day", group_by=("status",), by_date="on_day"),
    ),
    ReportDefinition(
        "people.leave_balance",
        "Leave balances",
        # a balance is the sum of its movements
        ReportShape(
            "people.leave_movement",
            group_by=("employee_id", "leave_type_id", "year"),
            totals=(Total("days"),),
        ),
    ),
    ReportDefinition(
        "people.leave_taken",
        "Leave taken",
        ReportShape(
            "people.leave_request",
            filters={"status": "approved"},
            group_by=("employee_id", "leave_type_id"),
            totals=(Total("days"),),
            by_date="from_day",
        ),
    ),
    ReportDefinition(
        "people.away",
        "Who is away",
        ReportShape(
            "people.leave_request",
            filters={"status": "approved"},
            columns=("employee_id", "leave_type_id", "from_day", "until_day", "days"),
            by_date="from_day",
        ),
    ),
    ReportDefinition(
        "people.attendance_by_person",
        "Attendance by person",
        ReportShape(
            "people.attendance_day",
            group_by=("employee_id", "status"),
            by_date="on_day",
        ),
    ),
    ReportDefinition(
        "people.late_early_by_person",
        "Late, early and corrections",
        ReportShape(
            "people.attendance_correction",
            group_by=("employee_id", "ask"),
            by_date="from_day",
        ),
    ),
    ReportDefinition(
        "people.staff_by_department",
        "Staff by department",
        ReportShape("people.employee", group_by=("department_id", "standing")),
    ),
)

employed.install()

module = module_manifest(
    *_RESOURCES,
    code="people",
    # a leaver's work in another module stands on "To hand over"
    links=(
        LinkRef("dotmac_people.workforce_leave:module", ("people", "workforce")),
        LinkRef("dotmac_people.party_link:module", ("people", "party")),
        LinkRef(
            "dotmac_people.mailbox_link:module",
            ("people", "integration", "access_link", "party"),
        ),
    ),
    works_with=(
        # the connection a work mailbox is made through, and the mailbox itself
        "integration",
        "people_mailbox",
        "reporting",
        "compliance_reporting",
        "staff_workspace",
        "template_studio",
        # what a few actions and sections need
        "payroll",
        "people_letters",
        "people_lists",
        "inbox_operations",
        "payables",
        # who a staff id names, for a claim another application sent
        "expenses",
        # and for a request another application sent to the store
        "inventory",
    ),
    contributions=(
        # plain data: People alone needs no integrator
        Contribution(
            "integration.capability_contracts", Partner("people", (_MAIL, {}))
        ),
        Contribution(NOTICE_DECLARATIONS_POINT, mailbox.CHOOSE_NOTICE),
        Contribution(NOTICE_DECLARATIONS_POINT, mailbox.STILL_OPEN_NOTICE),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in mailbox.TEXTS),
        Contribution("payables.own_staff", Partner("people", EmployedOn())),
        Contribution("expenses.staff", Partner("people", StaffById())),
        Contribution("inventory.staff", Partner("people", StaffById())),
        Contribution(TEAM_POINT, TEAM),
        Contribution("reporting.measures", headcount.MEASURE),
        Contribution(WORK_POINT, OPEN_ACCESS),
        Contribution(
            "inbox_operations.department_heads",
            Partner("people.department_heads", HEADS),
        ),
        Contribution("reporting.left_for_good", Partner("people", left_for_good)),
        Contribution(HOURLY_WORK, HourlyWork("dates", staff_dates.tell_dates)),
        Contribution(HOURLY_WORK, HourlyWork("handbook", handbook.remind)),
        Contribution(NOTICE_DECLARATIONS_POINT, handbook.UNREAD),
        Contribution(MESSAGE_TEXTS_POINT, handbook.TEXT),
        *(Contribution(NOTICE_DECLARATIONS_POINT, n) for n in staff_dates.NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in staff_dates.TEXTS),
        *(
            Contribution(NOTICE_DECLARATIONS_POINT, n)
            for n in grievance_notices.NOTICES
        ),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in grievance_notices.TEXTS),
        *(Contribution(REPORTS_POINT, r) for r in _REPORTS),
        Contribution("compliance_reporting.calendar_entries", CALENDAR_LEAVE),
        Contribution("compliance_reporting.calendar_entries", events.CALENDAR_EVENTS),
        Contribution(HOURLY_WORK, HourlyWork("events", events.remind)),
        Contribution(HOURLY_WORK, HourlyWork("openings", recruitment.close_past)),
        Contribution(HOURLY_WORK, HourlyWork("offers", recruitment.expire_offers)),
        Contribution(HOURLY_WORK, HourlyWork("destroy", recruitment.destroy_past)),
        Contribution(HOURLY_WORK, HourlyWork("roles", job_roles.give_confirmed)),
        Contribution(handover.HANDOVER, recruitment.HANDOVER_SEATS),
        *(Contribution(NOTICE_DECLARATIONS_POINT, n) for n in events.NOTICES),
        Contribution(NOTICE_DECLARATIONS_POINT, work_places.AWAY),
        Contribution(MESSAGE_TEXTS_POINT, work_places.AWAY_TEXT),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in events.TEXTS),
        Contribution(NOTICE_DECLARATIONS_POINT, job_roles.NOT_GIVEN),
        Contribution(MESSAGE_TEXTS_POINT, job_roles.NOT_GIVEN_TEXT),
        Contribution(NOTICE_DECLARATIONS_POINT, recruitment_public.ANSWERED),
        Contribution(MESSAGE_TEXTS_POINT, recruitment_public.ANSWERED_TEXT),
        Contribution(NOTICE_DECLARATIONS_POINT, recruitment_public.FULL),
        Contribution(MESSAGE_TEXTS_POINT, recruitment_public.FULL_TEXT),
        Contribution(NOTICE_DECLARATIONS_POINT, number_changes.REFUSED),
        Contribution(MESSAGE_TEXTS_POINT, number_changes.REFUSED_TEXT),
        Contribution(NOTICE_DECLARATIONS_POINT, falls.FALLS),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in falls.TEXTS),
        Contribution(NOTICE_DECLARATIONS_POINT, empty_posts.PASSED),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in empty_posts.TEXTS),
        *(Contribution(handover.HANDOVER, s) for s in handover_own.SOURCES),
    ),
    version="0.1.0a3",
    datasets=(headcount.DATA,),
    outbox_event_types=(HIRED, LEFT),
    core=False,
    short_code="people",
    migration_prefix="pe",
    migration_branch="people",
    tables=TENANT_TABLES,
    platform_tables=(),
    still_open=(
        # its day's job is what closes a leaver's sign-in and keys
        OpenWork(
            "employment_periods",
            "closed_at IS NULL AND taken_back_at IS NULL",
            "leavers whose access is still open; ended by their last day, by "
            "closing it now or by taking the ending back",
            keeps_on=True,
            ended_by=LEAVER_ROADS,
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        APP_KEY_GUARD_V1.name,
        COMPANY_CALENDAR_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    permissions=_PERMISSIONS,
    link_purposes=(recruitment_public.PURPOSE,),
    api_routers=(recruitment_public.router, staff_share.router),
    open_pages=(
        OpenPage(
            "GET",
            "/apply",
            "Openings the company put on the public page",
            per_address=(300, 900),
        ),
        OpenPage(
            "GET",
            "/apply/{opening_id}",
            "An opening the company put on the public page",
            per_address=(300, 900),
        ),
        OpenPage(
            "POST",
            "/apply/{opening_id}",
            "Somebody applies for a published opening",
            per_address=(10, 900),
            per_visitor=(10, 900),
            # the files it takes at the setting's highest, and the typed fields;
            # the route holds each company to its own setting first
            max_bytes=recruitment_public.FILES_A_PAGE_TAKES
            * int(RECRUITMENT_FILE_MB.max_value or 0)
            * 1024
            * 1024
            + recruitment_public.TYPED_BYTES,
            form="csrf",
        ),
    ),
    lists=(handover.HANDOVER_LIST,),
    column_catalogues=(handover.HANDOVER_CATALOGUE,),
    relations=(handover.HANDOVER_RELATION,),
    extension_points=(
        ExtensionPoint(
            headcount.GENDER_POINT,
            Partner,
            # counts only; the giver's right is asked first (`headcount._genders`)
            asks=(Ask("genders", when="save", shown="own_right"),),
        ),
        ExtensionPoint(
            final_papers.FINAL_PAPERS,
            final_papers.FinalPaper,
            asks=(
                Ask("ready", when="save", shown="own_right"),
                Ask("confirmed", when="save", shown="own_right"),
                Ask("listed", when="page", shown="own_right"),
            ),
        ),
        # each sort on the list to hand over, and counted on the form that ends
        # an employment, both under `people.employee.end`
        ExtensionPoint(
            handover.HANDOVER,
            handover.HandoverSource,
            asks=(
                Ask("items", when="save", shown="asker:people.handover"),
                Ask("give", when="save", writes=True, shown="nothing"),
            ),
            names={"right": "right"},
        ),
        ExtensionPoint(
            LEAVER_ROADS,
            LeaverRoad,
            asks=(
                Ask("run", when="save", writes=True, shown="nothing"),
                Ask("stuck", when="job", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            HIRED_HERE,
            HiredHere,
            asks=(Ask("heard", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ADDRESS_RECORDED,
            AddressRecorded,
            asks=(Ask("heard", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            LEAVE_ROADS,
            LeaveRoad,
            asks=(
                Ask("away", when="save", writes=True, shown="nothing"),
                Ask("back", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            SIGN_IN_ROADS,
            SignInRoad,
            asks=(
                Ask("close", when="save", writes=True, shown="nothing"),
                Ask("invite", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            birth_dates.BIRTH_DATES,
            birth_dates.BirthDates,
            asks=(
                Ask("record", when="save", writes=True, shown="nothing"),
                Ask("born", when="page", shown="own_right"),
                Ask("rights", when="page", shown="own_right"),
            ),
        ),
        ExtensionPoint(
            NEW_PERSON,
            NewStaffPerson,
            asks=(
                Ask("make", when="save", writes=True, shown="nothing"),
                Ask("confirm", when="save", writes=True, shown="nothing"),
                # a name is said only under the right the entry asks (D-1031)
                Ask("find", when="save", shown="own_right"),
            ),
            names={"asks_rights": "right"},
        ),
        # who sees: unsaid. A step's title is another module's, read here with
        # the staff record's private files.
        ExtensionPoint(STEP_PAPERS, StepPapers, asks=(Ask("listed", when="page"),)),
        ExtensionPoint(
            coming_up.BIRTHDAYS,
            coming_up.Birthdays,
            single=True,
            absent=Absence.LEFT_OUT,
            # for the register: seen on the list of people, where the column
            # and the filter ask ``coming_up.READ`` besides
            asks=(
                Ask("on", when="job", shown="asker:people.employee"),
                Ask("of", when="page", shown="asker:people.employee"),
            ),
        ),
        ExtensionPoint(
            HOURLY_WORK,
            HourlyWork,
            asks=(Ask("run", when="job", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ROTA_ROADS,
            RotaRoad,
            asks=(
                Ask("planned", when="save", writes=True, shown="nothing"),
                Ask("dropped", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            FINAL_PAY_ROADS,
            FinalPayRoad,
            asks=(Ask("make", when="save", writes=True, shown="nothing"),),
            names={"asks_rights": "right", "owed_right": "right"},
        ),
        ExtensionPoint(
            LEAVER_DUES,
            LeaverDues,
            asks=(Ask("owing", when="page"),),
            names={"asks_rights": "right"},
        ),
        # asked in a save and on a request's page: a call is said once, as the
        # stricter of the two
        ExtensionPoint(
            AWAY_WORK,
            AwayWork,
            asks=(Ask("count", when="save"),),
            names={"right": "right"},
        ),
        ExtensionPoint(
            PAID_ROADS,
            PaidRoad,
            asks=(Ask("words", when="page"), Ask("tell", when="save", writes=True)),
        ),
        ExtensionPoint(
            own_details.DETAILS_MISSING,
            own_details.DetailsMissing,
            asks=(
                Ask("missing", when="page"),
                Ask("shown", when="page"),
                Ask("told", when="page"),
            ),
            names={"asks_rights": "right"},
        ),
        ExtensionPoint(
            LETTERS,
            Letters,
            asks=(
                Ask("templates", when="save"),
                Ask("make", when="save", writes=True),
                Ask("issued", when="page"),
                Ask("case_templates", when="save"),
                Ask("case_make", when="save", writes=True),
                Ask("case_issued", when="page"),
            ),
        ),
        ExtensionPoint(MY_LISTS, MyList, asks=(Ask("rows", when="page"),)),
        ExtensionPoint(
            STAFF_LISTS,
            StaffList,
            asks=(Ask("start", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(COURSES, CoursesDone, asks=(Ask("of", when="page"),)),
    ),
    commands=_STEP_NAMES,
    audit_actions=(*_AUDIT, *_STEP_NAMES),
    words=(
        _PAPERS_PAGE,
        _DATES_PAGE,
        _TRAINING_PAGE,
        _DECIDING_PAGE,
        _RETURN_PAGE,
        *audit_words({**{name: name for name in _STEP_NAMES}, **_AUDIT}),
        _TITLE,
        _GROUP,
        _SECTION,
        _ME,
        _DECIDE,
    ),
    jobs=(
        JobSpec(
            code="people_leavers",
            handler="dotmac_people.tasks:close_due_job",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description=(
                "Close the access of people whose last day has passed; take on "
                "again those whose day has come."
            ),
            permissions=("people.rota_shift.publish",),
            pausable=False,
        ),
        JobSpec(
            code="staff_share",
            handler="dotmac_people.staff_share:job",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description="Keep the list of staff another application may read.",
        ),
    ),
    setting_domains=(str(DOMAIN),),
    health_sections=(employed.MAIL_DOMAINS,),
    settings_groups=(SettingsGroup("people", _GROUP, order=55),),
    settings_pages=(
        SettingsPageSpec(
            code="people.deciding",
            title=_DECIDING_PAGE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN),
                    SECOND_PERSON_OWN.key,
                    "switch",
                    section="own",
                    guards=True,
                    checks=(("people.employee.change",),),
                ),
                SettingsField(
                    str(DOMAIN),
                    CASE_ANSWER_DAYS.key,
                    "number",
                    section="own",
                    checks=(("people.discipline_case.decide",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    number_changes.NUMBERS_WAIT.key,
                    "switch",
                    section="own",
                    guards=True,
                    checks=(("people.employee.change",),),
                ),
                SettingsField(
                    str(DOMAIN), GRIEVANCE_MATTERS.key, "text", section="own", checks=()
                ),
            ),
            sections=(SettingsSection("own", _DECIDING_PAGE),),
            read="people.employee.change",
            manage="people.employee.change",
        ),
        SettingsPageSpec(
            code="people.return",
            title=_RETURN_PAGE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN), headcount.GROUPS.key, "text", section="groups"
                ),
            ),
            sections=(SettingsSection("groups", _RETURN_PAGE),),
            read="people.employee.change",
            manage="people.employee.change",
        ),
        SettingsPageSpec(
            code="people.dates",
            title=_DATES_PAGE,
            group="people",
            fields=(
                *(
                    SettingsField(str(DOMAIN), spec.key, "text", section="days")
                    for spec in DATE_DAYS.values()
                ),
                SettingsField(
                    str(DOMAIN), GREETING_LATE_DAYS.key, "number", section="days"
                ),
                SettingsField(str(DOMAIN), HANDBOOK_DAYS.key, "number", section="days"),
                SettingsField(
                    str(DOMAIN), STAFF_SHARE_LEFT_DAYS.key, "number", section="days"
                ),
                SettingsField(
                    str(DOMAIN), EVENT_REMINDER_DAYS.key, "text", section="days"
                ),
            ),
            sections=(SettingsSection("days", _DATES_PAGE),),
            read="people.employee.change",
            manage="people.employee.change",
        ),
        SettingsPageSpec(
            code="people.recruitment",
            title=_RECRUITING_PAGE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN), RECRUITMENT_LINK.key, "switch", section="recruiting"
                ),
                SettingsField(
                    str(DOMAIN),
                    RECRUITMENT_FILE_MB.key,
                    "number",
                    section="recruiting",
                ),
                SettingsField(
                    str(DOMAIN),
                    RECRUITMENT_PER_VISITOR.key,
                    "number",
                    section="recruiting",
                ),
                SettingsField(
                    str(DOMAIN), RECRUITMENT_PUBLIC.key, "switch", section="recruiting"
                ),
                SettingsField(
                    str(DOMAIN), RECRUITMENT_PER_DAY.key, "number", section="recruiting"
                ),
                SettingsField(
                    str(DOMAIN), ROLES_BEFORE_START.key, "switch", section="recruiting"
                ),
                SettingsField(
                    str(DOMAIN), RECRUITING.key, "switch", section="recruiting"
                ),
                *(
                    SettingsField(str(DOMAIN), spec.key, "number", section="recruiting")
                    for spec in (
                        RECRUITMENT_KEPT_DAYS,
                        RECRUITMENT_OFFER_DAYS,
                        RECRUITMENT_PER_ADDRESS,
                    )
                ),
                *(
                    SettingsField("auth", spec.key, "number", section="recruiting")
                    for spec in recruitment_public.PURPOSE.settings()
                ),
            ),
            sections=(SettingsSection("recruiting", _RECRUITING_PAGE),),
            read="people.employee.change",
            manage="people.employee.change",
        ),
        SettingsPageSpec(
            code="people.training",
            title=_TRAINING_PAGE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN), TRAINING_SKILLS.key, "switch", section="skills"
                ),
                SettingsField(
                    str(DOMAIN), TRAINING_LEVEL.key, "number", section="skills"
                ),
            ),
            sections=(SettingsSection("skills", _TRAINING_PAGE),),
            read="people.employee.change",
            manage="people.employee.change",
        ),
        SettingsPageSpec(
            code="people.final_papers",
            title=_PAPERS_PAGE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN), FINAL_PAPERS_BY_LINK.key, "switch", section="papers"
                ),
                SettingsField(
                    str(DOMAIN), FINAL_PAPERS_ADDRESS.key, "text", section="papers"
                ),
                SettingsField(
                    str(DOMAIN), COMPANY_MAIL_DOMAINS.key, "text", section="papers"
                ),
            ),
            sections=(SettingsSection("papers", _PAPERS_PAGE),),
            read="people.final_papers.change",
            manage="people.final_papers.change",
        ),
        SettingsPageSpec(
            code="people.leave",
            title=_TITLE,
            group="people",
            fields=(
                SettingsField(
                    str(DOMAIN),
                    LEAVE_AFTER_MONTHS.key,
                    "number",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    PROPOSE_ABSENCES.key,
                    "switch",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    COLLEAGUES_SEE_AWAY.key,
                    "switch",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN), HOURS_COUNT.key, "choice", section="leave", checks=()
                ),
                SettingsField(
                    str(DOMAIN), TELL_LEAVE.key, "switch", section="leave", checks=()
                ),
                SettingsField(
                    str(DOMAIN), ASK_LOCATION.key, "switch", section="leave", checks=()
                ),
                SettingsField(
                    str(DOMAIN),
                    NIGHT_HOURS.key,
                    "number",
                    section="leave",
                    checks=(("people.attendance_correction.change",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    ARRIVAL_DISTANCE.key,
                    "number",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN), TELL_NOTICE.key, "switch", section="leave", checks=()
                ),
                SettingsField(
                    str(DOMAIN), TELL_HANDOVER.key, "switch", section="leave", checks=()
                ),
                SettingsField(
                    str(DOMAIN),
                    WAIT_FOR_RETURN.key,
                    "switch",
                    section="leave",
                    checks=(("people.employee.end",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    MAIL_PAYSLIPS.key,
                    "switch",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    PAYSLIP_LINK_TRIES.key,
                    "number",
                    section="leave",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    ENCASH_DAYS_A_YEAR.key,
                    "number",
                    section="leave",
                    checks=(("people.leave_encashment.approve",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    ENCASH_DAYS_KEPT.key,
                    "number",
                    section="leave",
                    checks=(("people.leave_encashment.approve",),),
                    guards=True,
                ),
            ),
            sections=(SettingsSection("leave", _SECTION),),
            read="people.leave_type.read",
            manage="people.leave_type.change",
        ),
    ),
    web_surfaces=(
        LEAVE_SURFACE,
        WebSurfaceContribution(
            code="people_pages",
            facet="staff_admin",
            routers=(web.router,),
            navigation=(
                _nav("my_work", "me", 20),
                _nav("leave_to_decide", "decide", 21),
            ),
            pages=(
                WebPage("me", _ME),
                WebPage("decide", _DECIDE),
                WebPage("people_handover", _HANDOVER),
            ),
            templates=TemplatePackage(namespace="people", root=web.template_dir()),
            static_assets=StaticPackage(namespace="people", root=web.static_dir()),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
)

for _model, _steps in _STEPS:
    actions_of(_model, module=module, steps=_steps)

__all__ = ["module"]

offer_example(
    RuleExample(
        "people.leave_cover",
        "Leave approved: make a task to arrange cover",
        "leave_request",
        "status",
        "task",
        event_value="approved",
        values=(
            ("title", "Arrange cover"),
            ("description", "Leave was approved. Say who covers the work."),
        ),
    )
)
