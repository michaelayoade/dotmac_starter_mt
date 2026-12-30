"""Installable declaration for tenant Compliance Reporting."""

from typing import Any

from dotmac_kernel import record_kind
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.dataset_query import asked_by
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.modules import EventHandlerSpec, LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.report_declarations import (
    LAYOUT_EXAMPLES_POINT,
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from sqlalchemy import select

from dotmac_compliance_reporting import definitions as _definitions
from dotmac_compliance_reporting import (
    figure_share,
    headcount,
    holders,
    other_figures,
    regulator_categories,
    regulator_figures,
    sent,
    sent_steps,
)
from dotmac_compliance_reporting.calendar import (
    CALENDAR_CODE,
    MANAGER_AFTER,
    SOON_DAYS,
    TELL_BEFORE,
    TELL_LATE,
)
from dotmac_compliance_reporting.coming import DAYS_AHEAD, ENTRIES_POINT
from dotmac_compliance_reporting.duty_actions import (
    DUTY_ACTIONS,
    DUTY_LIST_ACTIONS,
    PERIOD_ACTIONS,
)
from dotmac_compliance_reporting.duty_file import FIGURES_POINT, FILE_MAKERS_POINT
from dotmac_compliance_reporting.models import (
    TENANT_TABLES,
    DutyPeriod,
    FigureShared,
    HeadcountStatement,
    OtherFigure,
    OtherHeadcount,
    RegulatorCategory,
    ReportingObligation,
    SentFile,
)
from dotmac_compliance_reporting.proofs import (
    MANAGER_POINT,
    PROOF_POINT,
    ManagerSource,
)
from dotmac_compliance_reporting.web import DO, MANAGE, PAGE_TITLE, READ, SURFACE
from dotmac_compliance_reporting.work import DUTIES

_AUDIT = {
    "compliance_reporting.calendar.set": "Duty rhythm set",
    "compliance_reporting.calendar.term_set": "Duty rule set",
    "compliance_reporting.calendar.switched": "Duty switched",
    "compliance_reporting.period.done": "Duty done",
    "compliance_reporting.period.not_applicable": "Duty marked as not applying",
    "compliance_reporting.period.reopened": "Duty reopened",
}

_GROUP = LocalizedText("compliance_reporting.group_settings", "Duties")
_PAGE = LocalizedText("compliance_reporting.page_settings", "Duties")
_SECTION = LocalizedText("compliance_reporting.section_calendar", "Calendar")
_READ_SETTINGS = "compliance_reporting.settings.read"
#: Confirming and taking back a counted headcount: not the right that counts.
_SHARE_COUNT = "compliance_reporting.headcount.share"
_YES = ("True", "true")
_MANAGE_SETTINGS = "compliance_reporting.settings.manage"

#: Ready-made reports this module ships.
_REPORTS = (
    ReportDefinition(
        "compliance_reporting.duty_periods",
        "Duties by status",
        ReportShape("compliance_reporting.periods", group_by=("status",)),
        dashboard="compliance",
    ),
    ReportDefinition(
        "compliance_reporting.duties",
        "Duties by place",
        ReportShape("compliance_reporting.duties", group_by=("jurisdiction",)),
    ),
)


def _my_periods(viewer: Viewer) -> Any:
    """By the one rule of who holds a duty: the person or role, else the
    manager."""
    db: Any = viewer.db
    # the session is one company's: row security keeps the others' duties out
    mine = [
        duty.id
        for duty in db.scalars(select(ReportingObligation))
        if viewer.person_id in holders.holders(db, duty.tenant_id, duty)
    ]
    return DutyPeriod.obligation_id.in_(mine)


#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "calendar.soon_days": (),
    "calendar.days_ahead": (),
    "calendar.company_calendar": (),
    "calendar.tell_before": (),
    "calendar.tell_late": (),
    "calendar.manager_after_days": (),
    "return.figures": (),
    "share.periods": (),
    "share.days_after": (),
    "figures.received_max_hours": (),
}

module = module_manifest(
    resource(
        ReportingObligation,
        changes=False,
        actions=(*DUTY_ACTIONS, *DUTY_LIST_ACTIONS),
        sections=(
            EntriesSection(
                "waiting_files",
                LocalizedText(
                    "compliance_reporting.section.waiting_files",
                    "Files waiting for a look",
                ),
                sent.waiting_for_a_look,
                read=_definitions.SENT_READ,
            ),
        ),
    ),
    resource(
        DutyPeriod,
        changes=False,
        actions=PERIOD_ACTIONS,
        # "mine": the periods of the duties the asking person holds now
        saved_filters=(asked_by("mine", _my_periods, reads=True),),
        filter_words=(
            FilterSpec(
                "mine",
                LocalizedText("compliance_reporting.filter.mine", "Mine"),
                options=(
                    ("yes", LocalizedText("compliance_reporting.filter.yes", "Yes")),
                ),
            ),
        ),
    ),
    resource(
        SentFile,
        changes=False,
        file_rights=sent.file_rights,
        kept_files=sent.KEPT_FILES,
        files_told=sent.files_changed,
    ),
    resource(FigureShared, create=figure_share.share, change=figure_share.change),
    resource(
        RegulatorCategory,
        create=regulator_categories.add,
        change=regulator_categories.change,
    ),
    resource(OtherFigure, changes=False),
    resource(
        HeadcountStatement,
        create=headcount.prepare,
        changes=False,
        asks_rights=headcount.asked,
        actions=(
            record_kind.action(
                "share",
                LocalizedText(
                    "compliance_reporting.action.headcount_share", "Confirm and share"
                ),
                _SHARE_COUNT,
                headcount.share,
                applies_to=lambda row: str(row.get("confirmed")) not in _YES,
                confirm=LocalizedText(
                    "compliance_reporting.action.headcount_share.effect",
                    "A very small group can point at one person. Whether the "
                    "return may show it is for you to judge.",
                ),
            ),
            record_kind.action(
                "take_back",
                LocalizedText(
                    "compliance_reporting.action.headcount_take_back", "Take back"
                ),
                _SHARE_COUNT,
                headcount.take_back,
                applies_to=lambda row: str(row.get("confirmed")) in _YES,
                confirm=LocalizedText(
                    "compliance_reporting.action.headcount_take_back.effect",
                    "The numbers are no longer shared.",
                ),
            ),
        ),
    ),
    resource(OtherHeadcount, changes=False),
    code="compliance_reporting",
    version="0.1.0a1",
    core=False,
    short_code="compliance",
    migration_prefix="cr",
    migration_branch="compliance_reporting",
    #: Invoices start duties; people and banks may say who and what is done.
    works_with=("accounting", "billing", "people", "reporting", "staff_workspace"),
    links=(
        # who takes over a person's duties: their manager in the staff directory
        LinkRef(
            "dotmac_compliance_reporting.people_duties_link:module",
            ("people", "compliance_reporting"),
        ),
    ),
    contributions=(
        *(Contribution(REPORTS_POINT, r) for r in _REPORTS),
        Contribution(WORK_POINT, DUTIES),
        Contribution(LAYOUT_EXAMPLES_POINT, regulator_figures.LAYOUT),
    ),
    datasets=(regulator_figures.DATA,),
    api_routers=(figure_share.router, headcount.router),
    extension_points=(
        ExtensionPoint(
            FILE_MAKERS_POINT,
            Partner,
            asks=(
                # who sees address, choices and state: unsaid. What they answer is
                # kept on the duty (read with duties) or told in a notice, so
                # no one right says who sees it.
                Ask("address", when="save"),
                Ask("choices", when="save"),
                Ask("state", when="save"),
                Ask(
                    "make",
                    when="job",
                    shown="asker:compliance_reporting.sent_file",
                    writes=True,
                ),
                Ask("send", when="job", writes=True),
            ),
        ),
        ExtensionPoint(
            FIGURES_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask(
                    "open_in",
                    when="job",
                    shown="asker:compliance_reporting.sent_file",
                ),
            ),
        ),
        ExtensionPoint(
            PROOF_POINT,
            Partner,
            asks=(
                # who sees: unsaid. The outcome is kept on the period and shown
                # on the calendar page too, under the calendar's right.
                Ask("check", when="save"),
            ),
        ),
        ExtensionPoint(
            MANAGER_POINT,
            ManagerSource,
            asks=(Ask("manager", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            other_figures.SOURCES_POINT,
            Partner,
            asks=(Ask("current", when="page"),),
        ),
        ExtensionPoint(
            headcount.SOURCES_POINT,
            Partner,
            asks=(Ask("current", when="page"),),
        ),
        ExtensionPoint(
            ENTRIES_POINT,
            Partner,
            asks=(Ask("days", when="page", shown="own_right"),),
        ),
    ),
    event_handlers=tuple(
        EventHandlerSpec(
            event_type=f"billing.invoice.document.fact.v{version}",
            name=f"compliance_reporting.invoice_made_v{version}",
            handler="dotmac_compliance_reporting.events:invoice_made",
            # Invoices made while the module was off start no duty.
            after_absence="nothing",
        )
        for version in (1, 2, 3)
    )
    + (
        EventHandlerSpec(
            event_type="people.employee.hired.v1",
            name="compliance_reporting.employee_hired",
            handler="dotmac_compliance_reporting.events:employee_hired",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="accounting.period.closed.v1",
            name="compliance_reporting.month_closed",
            handler="dotmac_compliance_reporting.events:month_closed",
            after_absence="nothing",
        ),
    ),
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    setting_domains=("compliance_reporting",),
    permissions=(
        PermissionSpec(READ, "See what is due", default_roles=("admin",)),
        PermissionSpec(DO, "Mark a duty done", default_roles=("admin",)),
        PermissionSpec(
            _definitions.SYSTEM,
            "Held by nobody: what a duty sending its file notes on it.",
            default_roles=(_definitions.SYSTEM,),
            sensitive=True,
        ),
        PermissionSpec(
            _definitions.DUTIES_READ, "See the duties", default_roles=("admin",)
        ),
        PermissionSpec(
            _definitions.PERIODS_READ, "See duty periods", default_roles=("admin",)
        ),
        PermissionSpec(
            _definitions.SENT_READ, "See what was sent", default_roles=("admin",)
        ),
        PermissionSpec(
            figure_share.READ_SCOPE,
            "Read the shared figures with a key.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            _SHARE_COUNT,
            "Confirm a headcount statement and share it, or take it back.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            headcount.READ_SCOPE,
            "Read the confirmed staff numbers with a key.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "compliance_reporting.regulator_category.read",
            "See under which categories complaints are filed",
            default_roles=("admin",),
        ),
        PermissionSpec(MANAGE, "Set up duties", default_roles=("admin",)),
        PermissionSpec(_READ_SETTINGS, "Read duty settings", default_roles=("admin",)),
        PermissionSpec(
            _MANAGE_SETTINGS, "Change duty settings", default_roles=("admin",)
        ),
    ),
    jobs=(
        JobSpec(
            code="compliance_reporting.other_figures_current",
            handler="dotmac_compliance_reporting.jobs:run_other_figures_current",
            plane="tenant",
            interval_seconds=300,
            description="Mark another application's figures no longer current.",
        ),
        JobSpec(
            code="compliance_reporting.figure_share",
            handler="dotmac_compliance_reporting.figure_share:job",
            plane="tenant",
            interval_seconds=3600,
            description="Keep the figures other applications read.",
            mode="own_session",
            acts_for="stored_person",
            stored_person="dotmac_compliance_reporting.models:FigureShared.shared_by",
        ),
        JobSpec(
            code="fill_periods",
            handler="dotmac_compliance_reporting.jobs:run_fill_periods",
            plane="tenant",
            # Opening the page writes nothing: this does.
            interval_seconds=3600,
            description="Make the coming periods of each duty.",
        ),
        JobSpec(
            code="duty_files",
            handler="dotmac_compliance_reporting.duty_file:run_duty_files",
            plane="tenant",
            interval_seconds=3600,
            description="Make, and where switched on send, the duties' files.",
            # one transaction a period, with the rights of who set the duty's file
            mode="own_session",
            acts_for="stored_person",
            stored_person=(
                "dotmac_compliance_reporting.models:ReportingObligation.file_by"
            ),
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="compliance_reporting.general",
            title=_PAGE,
            group="compliance_reporting",
            fields=tuple(
                SettingsField(
                    str(spec.domain),
                    spec.key,
                    shape,
                    section="calendar",
                    checks=_SETTING_CHECKS.get(spec.key),
                )
                for spec, shape in (
                    (SOON_DAYS, "number"),
                    (DAYS_AHEAD, "number"),
                    (CALENDAR_CODE, "text"),
                    (TELL_BEFORE, "text"),
                    (TELL_LATE, "switch"),
                    (MANAGER_AFTER, "number"),
                    (regulator_figures.FIGURES, "text"),
                    (figure_share.PERIODS, "text"),
                    (figure_share.DAYS_AFTER, "number"),
                    (other_figures.MAX_HOURS, "number"),
                )
            ),
            sections=(SettingsSection("calendar", _SECTION),),
            search=("duty", "compliance", "calendar"),
            read=_READ_SETTINGS,
            manage=_MANAGE_SETTINGS,
        ),
    ),
    settings_groups=(SettingsGroup("compliance_reporting", _GROUP, order=81),),
    words=(PAGE_TITLE, _GROUP, _PAGE, _SECTION, *audit_words(_AUDIT)),
    audit_actions=tuple(a for a in _AUDIT),
    web_surfaces=(SURFACE,),
)
sent_steps.wire(module)
__all__ = ["module"]

# the words this module's history lines are written under, and their records
history_word("compliance_reporting.duty", "duty", "duty_period")
