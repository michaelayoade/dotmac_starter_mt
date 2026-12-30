"""The whole ticketing module: the core and its screens, one module, ``ticketing``.

Compose this ``module``. ``dotmac_ticketing.manifest.module`` is the same module
without screens, for an application that draws none: it loads on the kernel
floor and imports no UI part.

The screens also need ``records`` (the recycle bin), ``files`` (attachments) and
``customers``. Tables, rights and settings are the core's; the screens own none.
The list, the record page and the forms are `screens.tickets`.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from dotmac_customers import TIMELINE_POINT
from dotmac_files import FILE_USES_POINT, RECORD_FILES_POINT
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.report_declarations import LAYOUT_EXAMPLES_POINT, REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT, WorkSource
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_records import RECORD_TYPE_POINT

from dotmac_ticketing import ticket_record_type
from dotmac_ticketing.made_from import made_from_conversation
from dotmac_ticketing.manifest import module as core
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.own_tickets import OwnTickets
from dotmac_ticketing.risk import MANY_TICKETS
from dotmac_ticketing.screens import commands as _commands
from dotmac_ticketing.screens import complaints
from dotmac_ticketing.screens import effects as _effects
from dotmac_ticketing.screens.customer_events import TICKETS as TICKET_EVENTS
from dotmac_ticketing.screens.definitions import RUNNING
from dotmac_ticketing.screens.files import RECORD_FILES, TICKET_REPLY_FILES
from dotmac_ticketing.screens.hours_waiting import HOURS_NOT_APPLIED
from dotmac_ticketing.screens.measures import FACTS, MEASURES, SOLVINGS
from dotmac_ticketing.screens.points import OUTAGE_POINT
from dotmac_ticketing.screens.ready_reports import READY_REPORTS
from dotmac_ticketing.screens.router import router as api_router
from dotmac_ticketing.screens.staff_figures import BY_PERSON, STAFF_FIGURES
from dotmac_ticketing.screens.standing import OPEN
from dotmac_ticketing.screens.tickets import (
    CATEGORIES,
    CODE,
    COMMENTS,
    COMPLAINT_CLASSES,
    FIGURES,
    REASONS,
    SETTINGS,
    TICKETS,
)

_LIST = TICKETS.kind.declared.spec
_SETUP = (CATEGORIES, REASONS, SETTINGS, COMPLAINT_CLASSES)

_SETUP_TITLES = (
    (
        LocalizedText("ticketing.page.categories", "Ticket categories"),
        LocalizedText("ticketing.page.category", "Ticket category"),
    ),
    (
        LocalizedText("ticketing.page.reasons", "Ticket reasons"),
        LocalizedText("ticketing.page.reason", "Ticket reason"),
    ),
    (
        LocalizedText("ticketing.page.settings", "Ticket settings"),
        LocalizedText("ticketing.page.setting", "Ticket setting"),
    ),
    (
        LocalizedText("ticketing.page.complaint_classes", "Complaint classes"),
        LocalizedText("ticketing.page.complaint_class", "Complaint class"),
    ),
)

_GROUP = LocalizedText("ticketing.settings.group", "Tickets")
_FILES = LocalizedText("ticketing.settings.files", "Customers' files")
_CLOSING = LocalizedText("ticketing.settings.closing", "Closing a customer")

module = replace(
    core,
    dependencies=(*core.dependencies, "records", "files", "customers"),
    # a customer answers their own ticket, where there is a portal
    links=(
        *core.links,
        LinkRef(
            "dotmac_ticketing.screens.portal:module",
            ("ticketing", "portal", "files", "records", "customers"),
        ),
        LinkRef("dotmac_ticketing.chosen_link:module", ("ticketing", "workforce")),
    ),
    # a ticket names records of these, where they are on
    works_with=(
        *core.works_with,
        "services",
        "network_inventory",
        "billing",
        "work_orders",
        "integration",
        "reporting",
        "staff_workspace",
        "inbox",
        # the ticket shows who the assignment rules chose
        "workforce",
        # who asks a store sees the requests of their own tickets
        "inventory",
    ),
    extension_points=(
        *core.extension_points,
        ExtensionPoint(
            OUTAGE_POINT,
            Partner,
            asks=(
                Ask("for_staff", when="page", shown="own_right"),
                # a customer's own faults: the giver says which fields
                Ask("for_customer", when="page"),
            ),
        ),
    ),
    event_handlers=(
        *core.event_handlers,
        EventHandlerSpec(
            event_type="work_orders.visit.sent_back.v1",
            name="ticketing.visit_sent_back",
            handler="dotmac_ticketing.screens.visits:visit_sent_back",
            after_absence="nothing",
        ),
    ),
    setting_domains=(*core.setting_domains, "ticketing"),
    settings_groups=(
        *core.settings_groups,
        SettingsGroup("ticketing", _GROUP, order=59),
    ),
    settings_pages=(
        *core.settings_pages,
        SettingsPageSpec(
            code="ticketing.closing",
            title=_CLOSING,
            group="ticketing",
            fields=(
                SettingsField(
                    "ticketing",
                    "close_open_tickets",
                    "choice",
                    section="closing",
                    checks=(("customers.manage",),),
                    guards=True,
                ),
                SettingsField(
                    "ticketing",
                    "reopened_unsolved_days",
                    "number",
                    section="closing",
                    checks=(),
                ),
            ),
            sections=(SettingsSection("closing", _CLOSING),),
            read="ticketing.administer",
            manage="ticketing.administer",
        ),
        SettingsPageSpec(
            code="ticketing.files",
            title=_FILES,
            group="ticketing",
            fields=tuple(
                SettingsField(
                    "files",
                    f"{TICKET_REPLY_FILES.use.code}.{name}",
                    widget,
                    section="files",
                )
                for name, widget in (
                    ("extensions", "list_of_values"),
                    ("max_bytes", "number"),
                    ("per_record", "number"),
                    ("per_hour", "number"),
                    ("purge", "switch"),
                )
            ),
            sections=(SettingsSection("files", _FILES),),
            read="ticketing.administer",
            manage="ticketing.administer",
        ),
    ),
    words=(
        _GROUP,
        _FILES,
        _CLOSING,
        *core.words,
        *TICKETS.words,
        LocalizedText("ticketing.module_name", "Tickets"),
    ),
    settings_exempt=(
        *core.settings_exempt,
        SettingsExempt("wording", "ticketing.words", "words_page"),
        # A person's own column choice for the list.
        SettingsExempt("wording", f"{CODE}.columns", "person_choice"),
    ),
    api_routers=[
        *core.api_routers,
        api_router,
        TICKETS.api,
        *(one.api for one in _SETUP),
    ],
    contributions=(
        *core.contributions,
        Contribution("inventory.own_jobs", Partner("ticketing", OwnTickets())),
        Contribution("customers.still_stands", Partner("ticketing.tickets", OPEN)),
        Contribution(TIMELINE_POINT, Partner("ticketing.tickets", TICKET_EVENTS)),
        *(Contribution(MEASURES_POINT, measure) for measure in MEASURES),
        Contribution(
            "inbox.made_from_conversation",
            Partner(
                "ticketing.conversations",
                SimpleNamespace(made=made_from_conversation),
            ),
        ),
        Contribution("customers.risk_facts", Partner("ticketing.many", MANY_TICKETS)),
        *(Contribution(REPORTS_POINT, report) for report in READY_REPORTS),
        *(Contribution(REPORTS_POINT, report) for report in complaints.REPORTS),
        *(Contribution(MEASURES_POINT, one) for one in complaints.MEASURES),
        *(Contribution(LAYOUT_EXAMPLES_POINT, one) for one in complaints.LAYOUTS),
        Contribution(REPORTS_POINT, BY_PERSON),
        Contribution(RECORD_TYPE_POINT, ticket_record_type()),
        *(Contribution(RECORD_FILES_POINT, one) for one in RECORD_FILES),
        Contribution(FILE_USES_POINT, TICKET_REPLY_FILES.use),
        Contribution(
            WORK_POINT,
            WorkSource(
                "ticketing.tickets",
                model=TenantTicket,
                holder="assigned_to_id",
                statuses=tuple(RUNNING),
                team="assigned_team_id",
                due="due_at",
                first=("priority", ("high", "urgent")),
                take="take",
                finish="resolve",
            ),
        ),
        Contribution(WORK_POINT, HOURS_NOT_APPLIED),
        # what may be told to an outside address: number and status only
        Contribution(
            "integration.told_outside",
            Partner("ticketing", {"ticket": {"number": "number", "status": "status"}}),
        ),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(TICKETS.web, *(one.web for one in _SETUP)),
            navigation=(
                WebNavItem(
                    code="ticketing.tickets",
                    region="primary",
                    label=None,
                    route_name=_LIST.route,
                    order=30,
                ),
            ),
            pages=(
                WebPage(_LIST.route, LocalizedText("ticketing.page.list", "Tickets")),
                WebPage(
                    TICKETS.record.route,
                    LocalizedText("ticketing.page.detail", "Ticket"),
                ),
                *(
                    WebPage(route, title)
                    for one, titles in zip(_SETUP, _SETUP_TITLES, strict=True)
                    for route, title in zip(
                        (one.kind.declared.spec.route, one.record.route),
                        titles,
                        strict=True,
                    )
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    datasets=(
        FACTS,
        SOLVINGS,
        *core.datasets,
        STAFF_FIGURES,
        *complaints.DATASETS,
        TICKETS.data,
        COMMENTS.data,
        *(one.data for one in _SETUP),
    ),
    column_catalogues=(
        *core.column_catalogues,
        TICKETS.kind.declared.catalogue,
        COMMENTS.kind.declared.catalogue,
        *(one.kind.declared.catalogue for one in _SETUP),
    ),
    lists=(*core.lists, _LIST, *(one.kind.declared.spec for one in _SETUP)),
    # Ticketing owns the link to a customer: the list's filter asks the subject port.
    relations=(
        RelationSpec(
            key="tickets",
            label=LocalizedText("ticketing.relation.customer", "Tickets"),
            of="customer",
            list_code=CODE,
            filter="customer",
            create="create",
        ),
    ),
    records=(TICKETS.record, *(one.record for one in _SETUP)),
    jobs=(
        *core.jobs,
        JobSpec(
            code="confirmations",
            handler="dotmac_ticketing.screens.due:run_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=900,
            min_interval_seconds=60,
            max_interval_seconds=86400,
            hard_limit_seconds=600,
            description="Settle the confirmations whose waiting time has passed.",
        ),
    ),
    figures=FIGURES,
)

_commands.wire()
_effects.offer()

__all__ = ["module"]
