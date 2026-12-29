"""Installable manifest for performance: goals, appraisals, improvement plans,
scorecards and weekly meeting reports of staff. It needs the staff directory and
nothing else; what it says to other modules is there only when they are on."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import (
    Contribution,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import FilterSpec, ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import actions_of, names_of
from dotmac_kernel.records import EntriesSection, Entry, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import audit_words
from dotmac_people import competencies, left_of, staff_ids_of, team_of
from dotmac_people.prerequisites import (
    STAFF_DEPARTMENT_CATALOG_V1,
    STAFF_DIRECTORY_CATALOG_V1,
)
from sqlalchemy import and_, or_, select

from dotmac_performance import (
    appeals,
    appraisals,
    follow,
    goals,
    lists,
    measured,
    meetings,
    notices,
    plans,
    reports,
    rounds,
    settings,
)
from dotmac_performance.asks import ask, words
from dotmac_performance.team import EVERYONE, day_for

_CODE = "performance"
_APPRAISALS = words("settings.appraisals", "Appraisals")
_TITLE = words("settings.title", "Performance")
_GOALS = words("settings.goals", "Goals")


def _right(code: str, text: str, *, opens: tuple[str, ...] = ()) -> PermissionSpec:
    return PermissionSpec(code, text, default_roles=("admin",), opens=opens)


def _team(model: object) -> object:
    """A leader without the right to everybody sees their team's rows."""
    return lambda viewer: model.employee_id.in_(  # type: ignore[attr-defined]
        team_of(viewer.person_id, day_for(viewer.db, viewer.person_id))
    )


_STEPS = (
    (goals.Goal, goals.GOAL_STEPS),
    (lists.AppraisalTemplate, lists.TEMPLATE_STEPS),
    (rounds.AppraisalRound, rounds.ROUND_STEPS),
    (appraisals.Appraisal, appraisals.APPRAISAL_STEPS),
    (appraisals.AppraisalFeedback, {}),
    (plans.ImprovementPlan, plans.PLAN_STEPS),
    (plans.Scorecard, plans.CARD_STEPS),
    (meetings.MeetingReport, meetings.REPORT_STEPS),
    (meetings.MeetingTodo, {}),
    (appeals.AppraisalAppeal, appeals.STEPS),
)
_NAMES = tuple(name for model, _ in _STEPS for name in names_of(_CODE, model))

_SETTINGS_FIELDS = (
    (settings.GREEN_AT, "number", "goals"),
    (settings.AMBER_AT, "number", "goals"),
    (settings.HIGHEST_SCORE, "number", "appraisals"),
    (settings.FEWEST_UNNAMED, "number", "appraisals"),
    (settings.RATING_NAMES, "text", "appraisals"),
    (settings.SELF_DAYS, "number", "appraisals"),
    (settings.APPEAL_DAYS, "number", "appraisals"),
    (settings.MANAGER_DAYS, "number", "appraisals"),
    (settings.FINAL_DAYS, "number", "appraisals"),
    (settings.REMINDER_DAYS, "number", "appraisals"),
    (settings.CALIBRATION, "switch", "appraisals"),
    (settings.LOW_SCORE_PLAN, "switch", "appraisals"),
    (settings.LOW_SCORE_PERCENT, "number", "appraisals"),
)


def _not_mine(model: object) -> object:
    """A person never judges themselves: their own is read under My pages,
    whatever rights they hold."""
    return lambda viewer: model.employee_id.not_in(  # type: ignore[attr-defined]
        staff_ids_of(viewer.person_id)
    )


def _not_about_me(viewer: object) -> object:
    """Nobody reads who wrote about themselves, or what, whatever their right."""
    mine = staff_ids_of(viewer.person_id)
    return appraisals.AppraisalFeedback.appraisal_id.not_in(
        select(appraisals.Appraisal.id).where(
            appraisals.Appraisal.employee_id.in_(mine)
        )
    )


def _not_left(person: Any, day: date, column: Any, filtered: Any) -> Any:
    """``filtered`` without those past their last working day."""
    return and_(filtered, column.not_in(left_of(person, day)))


def _feedback_barred(viewer: object) -> object:
    """Staff lists, record pages, exports and the API hold no row without a
    name, so nothing there can be filtered back to who wrote it. Its words are
    read on the appraisal; the writer's own road is apart from this one."""
    return and_(
        _not_about_me(viewer),
        appraisals.AppraisalFeedback.anonymous.is_(False),
    )


def _led(model: object) -> object:
    """A plan is seen by the leader it names and the leader by reporting line,
    of somebody still here."""

    def own(viewer: Any) -> Any:
        day = day_for(viewer.db, viewer.person_id)
        return _not_left(
            viewer.person_id,
            day,
            model.employee_id,  # type: ignore[attr-defined]
            or_(
                model.employee_id.in_(  # type: ignore[attr-defined]
                    team_of(viewer.person_id, day)
                ),
                model.leader_id.in_(  # type: ignore[attr-defined]
                    staff_ids_of(viewer.person_id)
                ),
            ),
        )

    return own


def _reported_by(viewer: object) -> object:
    """A report is seen by its head and by who made it."""
    mine = staff_ids_of(viewer.person_id)
    return or_(
        meetings.MeetingReport.head_id.in_(mine),
        meetings.MeetingReport.made_by_id.in_(mine),
    )


def _my_appraisals(viewer: object) -> object:
    person = viewer.person_id  # type: ignore[attr-defined]
    day = day_for(viewer.db, person)  # type: ignore[attr-defined]
    mine = or_(
        appraisals.Appraisal.employee_id.in_(team_of(person, day)),
        appraisals.Appraisal.reviewer_id.in_(staff_ids_of(person)),
    )
    # named as reviewer or not, a leaver's appraisals are no longer a leader's
    return _not_left(person, day, appraisals.Appraisal.employee_id, mine)


_EMPLOYEE_FILTER = FilterSpec(
    "employee_id", words("filter.employee", "Staff member"), record="employee"
)

_GOAL_PAGES = resource(
    goals.Goal,
    filter_words=(_EMPLOYEE_FILTER,),
    create=goals.make_goal,
    sent_by=goals.propose_own,
    check=goals.check_goal,
    barred=_not_mine(goals.Goal),
    actions=(goals.RECORD_VALUE,),
    ask=(
        ask(
            "measure",
            "Comes by itself from",
            "select",
            required=False,
            options=measured.choices,
            from_file=True,
        ),
    ),
    sections=(follow.BEHIND,),
    sees_all=EVERYONE,
    own=_team(goals.Goal),
)


def _role_competencies(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(appraisals.Appraisal, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return competencies.entries(ctx, row.employee_id, limit=limit, offset=offset)


_ROLE_COMPETENCIES = EntriesSection(
    "competencies",
    T("performance.section.competencies", "Competencies for this role"),
    _role_competencies,
    read="people.person_competency.read",
)

_APPRAISAL_PAGES = resource(
    appraisals.Appraisal,
    filter_words=(_EMPLOYEE_FILTER,),
    lines=(resource(appraisals.AppraisalArea, change=appraisals.change_area),),
    change=appraisals.change_appraisal,
    actions=(appraisals.ASK_FEEDBACK,),
    sections=(appraisals.FEEDBACK_SECTION, _ROLE_COMPETENCIES),
    own_record=appraisals.own_appraisal,
    barred=_not_mine(appraisals.Appraisal),
    sees_all=EVERYONE,
    own=_my_appraisals,
)

_APPEAL_PAGES = resource(
    appeals.AppraisalAppeal,
    barred=appeals.hidden_from,
    create=appeals.enter_for,
    change=appeals.not_by_staff,
    ask=(ask("why_entered", "Why you enter it for them", "textarea"),),
    sent_by=appeals.new_own,
    own_picks={"appraisal_id": appeals.own_appraisals},
    own_record=appeals.own_record,
    asks_rights=lambda: (appeals.HANDLE,),
    sections=(
        EntriesSection(
            "given_to",
            T("performance.section.given_to", "Who can and can't read it"),
            appeals.people_of,
            read=appeals.HANDLE,
        ),
        EntriesSection(
            "same_appraisal",
            T("performance.section.same_appraisal", "Of the same appraisal"),
            appeals.same_appraisal,
            read=appeals.HANDLE,
        ),
    ),
)

_PLAN_PAGES = resource(
    plans.ImprovementPlan,
    filter_words=(_EMPLOYEE_FILTER,),
    create=plans.make_plan,
    lines=(resource(plans.ImprovementItem), resource(plans.ImprovementReview)),
    barred=_not_mine(plans.ImprovementPlan),
    sees_all=EVERYONE,
    # a doctor's letter may be among its files: they ask this too (D-1175)
    file_rights=lambda db, tenant_id, record_id: (plans.HEALTH,),
    asks_rights=lambda: (plans.HEALTH,),
    own=_led(plans.ImprovementPlan),
)

_CARD_PAGES = resource(
    plans.Scorecard,
    filter_words=(_EMPLOYEE_FILTER,),
    create=plans.make_card,
    barred=_not_mine(plans.Scorecard),
    lines=(resource(plans.ScorecardRow),),
    sees_all=EVERYONE,
    own=_team(plans.Scorecard),
)


def _of_employee(key: str, label: str, pages: object) -> RelationSpec:
    """A related list on the employee's page."""
    return RelationSpec(
        key=key,
        label=words(f"relation.{key}", label),
        of="employee",
        list_code=pages.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter="employee_id",
    )


module = module_manifest(
    resource(lists.ResultArea),
    resource(
        lists.GoalTemplate,
        actions=(goals.FROM_TEMPLATE,),
        asks_rights=rights_where_installed("performance.everyone.read"),
    ),
    resource(lists.AppraisalTemplate, lines=(resource(lists.TemplateArea),)),
    _GOAL_PAGES,
    resource(goals.GoalMeasure, actions=(goals.APPROVE_VALUE,), changes=False),
    resource(rounds.AppraisalRound),
    _APPRAISAL_PAGES,
    _APPEAL_PAGES,
    resource(
        appraisals.AppraisalFeedback,
        change=appraisals.change_feedback,
        barred=_feedback_barred,
    ),
    _PLAN_PAGES,
    _CARD_PAGES,
    resource(
        meetings.MeetingReport,
        lines=(
            resource(meetings.MeetingAttendee),
            resource(meetings.MeetingTodo),
        ),
        sees_all=EVERYONE,
        own=_reported_by,
    ),
    relations=(
        _of_employee("goals", "Goals", _GOAL_PAGES),
        _of_employee("appraisals", "Appraisals", _APPRAISAL_PAGES),
        _of_employee("improvement_plans", "Improvement plans", _PLAN_PAGES),
        _of_employee("scorecards", "Scorecards", _CARD_PAGES),
    ),
    code=_CODE,
    version="0.1.0a1",
    # goals and measures name people: Party owns them
    dependencies=("people", "party"),
    core=False,
    short_code="perf",
    migration_prefix="pf",
    migration_branch="performance",
    tables=(
        "result_areas",
        "goal_templates",
        "appraisal_templates",
        "template_areas",
        "goals",
        "goal_measures",
        "appraisal_rounds",
        "appraisals",
        "appraisal_areas",
        "appraisal_feedback",
        "appraisal_appeals",
        "appeal_people",
        "improvement_plans",
        "improvement_items",
        "improvement_reviews",
        "scorecards",
        "scorecard_rows",
        "meeting_reports",
        "meeting_attendees",
        "meeting_todos",
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        STAFF_DIRECTORY_CATALOG_V1.name,
        STAFF_DEPARTMENT_CATALOG_V1.name,
    ),
    permissions=(
        # held by nobody until an administrator names who handles appeals
        *(
            PermissionSpec(
                f"performance.appraisal_appeal.{verb}",
                text,
                default_roles=(f"performance.appraisal_appeal.{verb}",),
                sensitive=True,
            )
            for verb, text in (
                ("read", "Read appraisal appeals given to them."),
                ("change", "Keep appraisal appeals given to them."),
                ("handle", "Handle appraisal appeals."),
                ("answer", "Write, send and take back one's own appeal."),
            )
        ),
        _right(lists.SETTINGS, "Keep the settings lists of performance."),
        _right(EVERYONE, "See and work on the performance of everybody."),
        _right(goals.RECORD, "Record what a goal reached.", opens=(goals.READ,)),
        # nobody: a goal's middle status is taken when a value is measured
        PermissionSpec(
            goals.FOLLOW,
            "Set a goal's status from its value.",
            default_roles=(goals.FOLLOW,),
            sensitive=True,
        ),
        _right(goals.APPROVE, "Approve a measured value.", opens=(goals.READ,)),
        _right(
            appraisals.NAMES,
            "Read and manage feedback; never who wrote it without a name.",
        ),
        _right(plans.HEALTH, "See that health is a cause of an improvement plan."),
    ),
    works_with=("audit_history", "projects", "reporting", "template_studio"),
    contributions=(
        *(Contribution(NOTICE_DECLARATIONS_POINT, one) for one in notices.NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in notices.TEXTS),
        *(Contribution(REPORTS_POINT, one) for one in reports.READY),
        Contribution(
            "audit_history.hidden",
            Partner("performance", appraisals.hidden_history),
        ),
    ),
    jobs=(
        JobSpec(
            code="performance.daily",
            handler="dotmac_performance.follow:daily_job",
            plane="tenant",
            interval_seconds=86_400,
            max_interval_seconds=86_400,
            description="Bring measured goal values and remind of appraisals.",
            permissions=(goals.RECORD, appraisals.CHANGE),
        ),
    ),
    commands=_NAMES,
    audit_actions=_NAMES,
    words=(_TITLE, _GOALS, _APPRAISALS, *audit_words({name: name for name in _NAMES})),
    setting_domains=(_CODE,),
    settings_groups=(SettingsGroup(_CODE, _TITLE, order=57),),
    settings_pages=(
        SettingsPageSpec(
            code="performance.general",
            title=_TITLE,
            group=_CODE,
            fields=tuple(
                SettingsField(_CODE, spec.key, widget, section=section)
                for spec, widget, section in _SETTINGS_FIELDS
            ),
            sections=(
                SettingsSection("goals", _GOALS),
                SettingsSection("appraisals", _APPRAISALS),
            ),
            read=lists.SETTINGS,
            manage=lists.SETTINGS,
        ),
    ),
)

for _model, _steps in _STEPS:
    actions_of(_model, module=module, steps=_steps)

__all__ = ["module"]
