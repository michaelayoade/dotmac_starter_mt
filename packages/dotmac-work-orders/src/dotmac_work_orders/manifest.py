"""Installable declaration for tenant-scoped physical work execution."""

from dataclasses import replace
from types import SimpleNamespace

from dotmac_kernel.automation_port import RuleExample, offer_example
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import (
    QueryComputed,
    among,
    computed,
    given_only_while,
)
from dotmac_kernel.datasets import STAFF, Use
from dotmac_kernel.doctype_resource import AskedOf, module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef, ModulePlane, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.portal_auth import shown_only_when
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.waiting import WORK_POINT, WorkSource
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_work_orders import chosen, customer_devices, visit_share
from dotmac_work_orders import marks as _marks  # noqa: F401  (listens at import)
from dotmac_work_orders.billing import BILLED_POINT, PAYEE_POINT, ApprovedVisits
from dotmac_work_orders.calendar_entries import CALENDAR_VISITS
from dotmac_work_orders.caught_up import ReadyVisits, VisitNow
from dotmac_work_orders.coming import progress, who_comes
from dotmac_work_orders.costs import OwnStaffEarnings, VisitEarnings
from dotmac_work_orders.day import installers_show, my_day, visit_route
from dotmac_work_orders.definitions import (
    DONE_EVENT,
    EARNING_APPROVE,
    EARNING_READ,
    INSTALLER,
    MATERIAL_BOOK,
    REVIEW,
    SENT_BACK_EVENT,
    VISIT_CHANGE,
    ReviewPoint,
    VisitReview,
)
from dotmac_work_orders.expected import expected, waited, waiting
from dotmac_work_orders.field import (
    OUTSIDE_INSTALLERS_POINT,
    asked_of_installer,
    before_it_goes,
    material_used,
    press_arrived,
    press_left,
    time_worked,
    times_sent_back,
    you_earn,
)
from dotmac_work_orders.figures import FINISHED, MEASURES, SEE_ALL, days_agreed
from dotmac_work_orders.found import FIND_RIGHT
from dotmac_work_orders.hand_over import HandOver
from dotmac_work_orders.held import ORDER_HELD_POINT
from dotmac_work_orders.models import TENANT_TABLES, VisitMaterial, WorkOrder
from dotmac_work_orders.own_visits import OwnVisits
from dotmac_work_orders.phone import (
    CUSTOMERS_OWN,
    contractor_may_see,
    files_still_open,
)
from dotmac_work_orders.records import (
    APPROVAL_GROUND,
    APPROVED_GROUND,
    TICKET_POINT,
    make_visit,
    member_visits,
    new_address,
    plan_on_the_day,
    visit_check,
)
from dotmac_work_orders.review import own_material
from dotmac_work_orders.settings import (
    CONTRACTORS_SEE,
    KEPT_PRESS_TRIES,
    OTHERS_APPROVE_MATERIAL,
    PHONE_DAYS,
    REVIEW_BEFORE_APPROVAL,
    STARTING,
    TRAVEL,
    TRAVEL_MINUTES,
    TRAVEL_SPEED,
)
from dotmac_work_orders.sold import (
    CUSTOMER_PERSON_POINT,
    LINE_SERVICE_POINT,
    SALE_PERSON_POINT,
    SoldLines,
)
from dotmac_work_orders.sold_customer import (
    ADD_CUSTOMER,
    SALE_CUSTOMER_WORDS,
    SOLD_WITHOUT_CUSTOMER,
    TABS,
)
from dotmac_work_orders.standing import OPEN_VISITS
from dotmac_work_orders.travel import travel_before
from dotmac_work_orders.web import BUTTON, SURFACE, WORDS
from dotmac_work_orders.writing import WRITE_POINT, messages, of_conversation

READY_EVENT = "work_orders.installation.ready.v1"
_SEE = "work_orders.visit.read"
# a contractor reads the customer's details only around the visit, and sees
# visits at all only where the company says so
for _field in CUSTOMERS_OWN:
    given_only_while("visit", INSTALLER, _field, contractor_may_see)
given_only_while("visit", INSTALLER, "files", files_still_open)
shown_only_when("work_orders", INSTALLER, CONTRACTORS_SEE)

_SETTINGS = "work_orders.settings.manage"
_TITLE = LocalizedText("work_orders.settings.title", "Visits")
_SECTION = LocalizedText("work_orders.settings.visits", "Visits")
_APPROVAL_SECTION = LocalizedText("work_orders.settings.approval", "Approving a visit")
_CUSTOMERS_SECTION = LocalizedText(
    "work_orders.settings.customers", "What customers may do"
)
CUSTOMER_WRITTEN = "work_orders.customer_written"
ASKED_BACK = "work_orders.visit.asked_back"


def _right(code: str, description: str) -> PermissionSpec:
    """Who may change something may also open its page."""
    return PermissionSpec(
        code=code, description=description, default_roles=("admin",), opens=(_SEE,)
    )


def _private(one: QueryComputed) -> QueryComputed:
    return replace(one, column=replace(one.column, private=True))


#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "visit_start_installation": (),
    "visit_start_repair": (),
    "visit_start_survey": (),
    "visit_start_other": (),
}

module = module_manifest(
    resource(
        WorkOrder,  # type: ignore[arg-type]
        create=make_visit,
        sections=(chosen.SECTION,),
        others_decide={"approve": own_material},
        actions=(ADD_CUSTOMER,),
        tabs=TABS,
        saved_filters=(
            SOLD_WITHOUT_CUSTOMER,
            among("conversation", of_conversation),
        ),
        check=visit_check,
        # asked by the button to the visit's questionnaire (D-1780, web.py)
        asks_rights=rights_where_installed("forms.questionnaires.fill"),
        outside_figures={INSTALLER: my_day},
        outside_record={INSTALLER: visit_route},
        own_marks={INSTALLER: installers_show},
        asked_forms={
            INSTALLER: AskedOf(("in_progress", "paused"), asked_of_installer),
            # until a visit is done or cancelled, once it has been sent out
            STAFF: AskedOf(
                ("scheduled", "dispatched", "in_progress", "paused"),
                asked_of_installer,
            ),
        },
        computed=(
            computed("new_address", "New fixed address", new_address),
            computed("plan_on_the_day", "Plan on the day", plan_on_the_day),
            computed("material_used", "Material used", material_used),
            computed("times_sent_back", "Times sent back", times_sent_back),
            computed("travel_before", "Travel to this visit", travel_before),
            computed("time_worked", "Time worked", time_worked),
            # the reader's own amount only, so no right of its own
            _private(computed("you_earn", "You earn", you_earn)),
            computed("days_agreed", "Days agreed", days_agreed),
            computed("press_arrived", "Arrived, as pressed", press_arrived),
            computed("press_left", "Left, as pressed", press_left),
            computed("before_it_goes", "Check before it goes", before_it_goes),
            computed("who_comes", "Who comes", who_comes),
            computed("progress", "How far it is", progress),
            # on the record page only: no list, file or API carries it
            # private: never to an AI connection or a default layout, also where
            # a visit's free text is released
            _private(
                computed(
                    "customer_messages",
                    "Messages with the customer",
                    messages,
                    uses=Use.PAGE,
                )
            ),
        ),
        filter_words=(
            SALE_CUSTOMER_WORDS,
            FilterSpec(
                "installer_id",
                LocalizedText("work_orders.filter.installer", "Installer"),
                record="party",
            ),
            # the follow-ups a visit's own page lists
            FilterSpec(
                "follows_id",
                LocalizedText("work_orders.filter.follows", "Follows visit"),
                common=False,
                record="visit",
            ),
            FilterSpec(
                "ticket_id",
                LocalizedText("work_orders.filter.ticket", "Ticket"),
                record="ticket",
            ),
            FilterSpec(
                "service_id",
                LocalizedText("work_orders.filter.service", "Service"),
                record="service",
            ),
            FilterSpec(
                "change_request_id",
                LocalizedText("work_orders.filter.change", "Change request"),
                record="change_request",
            ),
            FilterSpec(
                "conversation",
                LocalizedText("work_orders.filter.conversation", "Conversation"),
                common=False,
                record="conversation",
            ),
        ),
    ),
    resource(VisitMaterial),  # type: ignore[arg-type]
    resource(ReviewPoint),
    resource(VisitReview),
    code="work_orders",
    # what lets approving a visit, and taking that back, move its own material
    command_grounds=(APPROVAL_GROUND, APPROVED_GROUND),
    keeps_money=True,
    # Visits not finished are counted by their running statuses.
    still_open=(
        OpenWork(
            "work_orders",
            "status = 'completed' AND material_booked_at IS NULL "
            "AND EXISTS (SELECT 1 FROM mod_workorders.visit_materials m "
            "WHERE m.tenant_id = work_orders.tenant_id "
            "AND m.work_order_id = work_orders.id AND m.quantity > 0)",
            "visits done whose used materials are not booked out of stock",
        ),
    ),
    version="0.1.0a2",
    dependencies=("party",),
    links=(
        LinkRef(
            "dotmac_work_orders.identity_paper_link:module",
            ("party", "work_orders", "files"),
        ),
        LinkRef(
            "dotmac_work_orders.customer_link:module", ("work_orders", "customers")
        ),
        # what a technician says of the customer's place during a visit
        LinkRef(
            "dotmac_work_orders.visit_place_link:module", ("customers", "work_orders")
        ),
        LinkRef("dotmac_work_orders.planning:module", ("work_orders", "workforce")),
        # a leaver's visits still ahead, for "To hand over"
        LinkRef(
            "dotmac_work_orders.people_care_link:module", ("people", "work_orders")
        ),
        LinkRef(
            "dotmac_work_orders.ticket_link:module",
            ("work_orders", "ticketing", "customers"),
        ),
    ),
    own_choices=(Partner("work_orders.visit", member_visits),),
    extension_points=(
        # "not held" from a switched-off order book would offer an unpaid visit
        ExtensionPoint(
            ORDER_HELD_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            LINE_SERVICE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:work_orders.visit"),),
        ),
        ExtensionPoint(
            WRITE_POINT,
            Partner,
            asks=(
                Ask("can", when="save", shown="nothing"),
                Ask("write", when="save", writes=True, shown="nothing"),
            ),
        ),
        # nobody paying visits: nobody is named, nothing holds an amount
        ExtensionPoint(
            PAYEE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("payee", when="save"), Ask("companies", when="page")),
        ),
        ExtensionPoint(
            BILLED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("billed", when="page"),
                Ask("why_held", when="save"),
                Ask("stands", when="save", writes="locks"),
                Ask("release", when="save", writes=True),
                Ask("elsewhere", when="page"),
                Ask("approved", when="save", writes=True),
                Ask("sent", when="save"),
                Ask("kept", when="save"),
                Ask("asking", when="page"),
                Ask("to_finish", when="job"),
                Ask("finished", when="job"),
                Ask("finishing_failed", when="job"),
                Ask("waiting", when="page"),
                Ask("ask_back", when="save", writes=True),
                Ask("leave", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            CUSTOMER_PERSON_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:work_orders.visit"),),
        ),
        ExtensionPoint(
            SALE_PERSON_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:work_orders.visit"),),
        ),
        ExtensionPoint(
            TICKET_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:work_orders.visit"),),
        ),
        # without anybody who holds contracts, only our own people are offered
        ExtensionPoint(
            OUTSIDE_INSTALLERS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("people", when="save"), Ask("why_not", when="page")),
        ),
    ),
    works_with=(
        "reporting",
        "compliance_reporting",
        "customers",
        "inventory",
        "payables",
        "pon_access",
        "projects",
        "sales",
        "service_changes",
        "services",
        "ticketing",
        "staff_workspace",
        # the visit shows who the assignment rules chose
        "workforce",
        # what was written to the customer from a visit
        "inbox",
    ),
    relations=(
        # also on a record merged away: its finished visits stay with it
        RelationSpec(
            "installed_visits",
            LocalizedText("work_orders.relation.installer", "Visits as installer"),
            of="party",
            list_code="work_orders.visit",
            filter="installer_id",
        ),
        RelationSpec(
            "follow_up_visits",
            LocalizedText("work_orders.relation.follow_ups", "Follow-up visits"),
            of="visit",
            list_code="work_orders.visit",
            filter="follows_id",
        ),
        RelationSpec(
            "conversation_visits",
            LocalizedText("work_orders.relation.conversation", "Visits"),
            of="conversation",
            list_code="work_orders.visit",
            filter="conversation",
        ),
        RelationSpec(
            "visits",
            LocalizedText("work_orders.relation.ticket", "Visits"),
            of="ticket",
            list_code="work_orders.visit",
            filter="ticket_id",
        ),
        RelationSpec(
            "service_visits",
            LocalizedText("work_orders.relation.service", "Visits"),
            of="service",
            list_code="work_orders.visit",
            filter="service_id",
        ),
        RelationSpec(
            "change_visits",
            LocalizedText("work_orders.relation.change", "Visits"),
            of="change_request",
            list_code="work_orders.visit",
            filter="change_request_id",
        ),
    ),
    record_buttons=(
        RecordButton(
            key="make_visit",
            label=LocalizedText("work_orders.button.make_visit", "Make a visit"),
            of="ticket",
            list_code="work_orders.visit",
            action="create",
            filter="ticket_id",
        ),
        RecordButton(
            key="visit_service",
            label=LocalizedText("work_orders.button.make_visit", "Make a visit"),
            of="service",
            list_code="work_orders.visit",
            action="create",
            filter="service_id",
        ),
        BUTTON,
    ),
    web_surfaces=(SURFACE,),
    setting_domains=("work_orders",),
    words=(
        *WORDS,
        _TITLE,
        _SECTION,
        _CUSTOMERS_SECTION,
        *audit_words(
            {
                CUSTOMER_WRITTEN: "Technician wrote to the customer",
                ASKED_BACK: "Asked the finance application for a visit back",
            }
        ),
    ),
    audit_actions=(CUSTOMER_WRITTEN, ASKED_BACK),
    settings_groups=(SettingsGroup("work_orders", _TITLE, order=62),),
    settings_pages=(
        SettingsPageSpec(
            code="work_orders.visits",
            title=_TITLE,
            group="work_orders",
            fields=(
                SettingsField(
                    "work_orders",
                    "sold_items_needing_a_visit",
                    "text",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "close_open_visits",
                    "choice",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "held_visit_roles",
                    "text",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "disputed_visit_roles",
                    "text",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "customers_choose_time",
                    "switch",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "technician_day",
                    "switch",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "installers_see",
                    "choice",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "installers_show_photos",
                    "switch",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "offered_days",
                    "number",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    PHONE_DAYS.key,
                    "number",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    TRAVEL.key,
                    "choice",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    TRAVEL_MINUTES.key,
                    "number",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    TRAVEL_SPEED.key,
                    "number",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    REVIEW_BEFORE_APPROVAL.key,
                    "switch",
                    section="approval",
                    guards=True,
                    checks=(("work_orders.material.book",),),
                ),
                SettingsField(
                    "work_orders",
                    OTHERS_APPROVE_MATERIAL.key,
                    "switch",
                    section="approval",
                    guards=True,
                    checks=(("work_orders.material.book",),),
                ),
                SettingsField(
                    "work_orders",
                    CONTRACTORS_SEE.key,
                    "switch",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "customers_move_visits",
                    "switch",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    KEPT_PRESS_TRIES.key,
                    "number",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "customer_move_notice_hours",
                    "number",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "customers_see_progress",
                    "switch",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "offered_hours",
                    "text",
                    section="customers",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "right_first_time_days",
                    "number",
                    section="visits",
                    checks=(),
                ),
                SettingsField(
                    "work_orders",
                    "service_ready_when",
                    "choice",
                    section="visits",
                    checks=(),
                ),
                *(
                    SettingsField(
                        "work_orders",
                        spec.key,
                        "text",
                        section="visits",
                        checks=_SETTING_CHECKS.get(spec.key),
                    )
                    for spec in STARTING.values()
                ),
            ),
            sections=(
                SettingsSection("visits", _SECTION),
                SettingsSection("approval", _APPROVAL_SECTION),
                SettingsSection("customers", _CUSTOMERS_SECTION),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    datasets=(FINISHED,),
    contributions=(
        *(Contribution(MEASURES_POINT, measure) for measure in MEASURES),
        Contribution("services.waited", Partner("work_orders", waited)),
        Contribution(
            "services.hand_over",
            Partner("work_orders", HandOver()),
            lets_see=LetsSee(
                (
                    "work_orders.visit.public_id",
                    "work_orders.visit.title",
                    "work_orders.visit.status",
                ),
                "Who hands a service over reads which visits are called off.",
            ),
        ),
        Contribution("compliance_reporting.calendar_entries", CALENDAR_VISITS),
        Contribution(
            WORK_POINT,
            WorkSource(
                "work_orders.visits",
                model=WorkOrder,
                holder="installer_id",
                statuses=("scheduled", "dispatched", "in_progress", "paused"),
                due="scheduled_start",
                finish="complete",
            ),
        ),
        Contribution(
            "customers.still_stands", Partner("work_orders.visits", OPEN_VISITS)
        ),
        Contribution(
            "projects.costs", Partner("work_orders.earnings", VisitEarnings())
        ),
        Contribution(
            "projects.costs",
            Partner("work_orders.own_staff_earnings", OwnStaffEarnings()),
        ),
        Contribution("payables.visit_source", Partner("work_orders", ApprovedVisits())),
        Contribution(
            "projects.visits",
            Partner("work_orders", VisitNow()),
            lets_see=LetsSee(
                ("work_orders.visit.completed_at",),
                "Projects keeps it as the day its step was done.",
                kept=True,
            ),
        ),
        Contribution("inventory.own_jobs", Partner("work_orders", OwnVisits())),
        Contribution("sales.line_work", Partner("work_orders.sold", SoldLines())),
        *customer_devices.CONTRIBUTIONS,
        Contribution("services.expected", Partner("work_orders", expected)),
        Contribution(
            "services.expected_work",
            Partner("work_orders", SimpleNamespace(waiting=waiting)),
            lets_see=LetsSee(
                (
                    "work_orders.visit.title",
                    "work_orders.visit.status",
                ),
                "Who starts a service reads which visits are still to come.",
            ),
        ),
        # for the daily catch-ups of who listens to READY_EVENT
        Contribution("services.installations", Partner("work_orders", ReadyVisits())),
        Contribution("service_changes.visits", Partner("work_orders", ReadyVisits())),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type="projects.task.visit_asked.v1",
            name="work_orders.visit_for_step",
            handler="dotmac_work_orders.records:visit_asked",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order_line.sold.v1",
            name="work_orders.visit_for_sold_line",
            handler="dotmac_work_orders.sold:line_sold",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order_line.cancelled.v1",
            name="work_orders.line_cancelled",
            handler="dotmac_work_orders.sold:line_cancelled",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order.cancelled.v1",
            name="work_orders.order_cancelled",
            handler="dotmac_work_orders.sold:order_cancelled",
            after_absence="nothing",
        ),
    ),
    core=False,
    short_code="workorders",
    migration_prefix="wo",
    migration_branch="work_orders",
    tables=TENANT_TABLES,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    outbox_event_types=(READY_EVENT, DONE_EVENT, SENT_BACK_EVENT),
    api_routers=(visit_share.router,),
    jobs=(
        JobSpec(
            code="visit_share",
            handler="dotmac_work_orders.visit_share:job",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            description="Keep the work order list other applications read.",
        ),
        JobSpec(
            code="name_services",
            handler="dotmac_work_orders.jobs:name_services",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            description="Name the service on visits drafted from a sold line.",
        ),
        JobSpec(
            code="kept_presses",
            handler="dotmac_work_orders.jobs:kept_presses",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            # only to do what a person pressed, and that person's right is asked
            permissions=(MATERIAL_BOOK, EARNING_APPROVE),
            description="Finish what was pressed once finance releases a visit.",
        ),
    ),
    permissions=(
        PermissionSpec(
            code=FIND_RIGHT,
            description="Let another application find visits (on a key).",
            default_roles=("admin",),
        ),
        _right(VISIT_CHANGE, "Plan and change visits."),
        _right(SEE_ALL, "See the figures of every technician."),
        _right(MATERIAL_BOOK, "Take the material of a visit out of stock."),
        PermissionSpec(
            code=EARNING_APPROVE,
            description="Approve what an installer earns.",
            default_roles=("admin",),
            opens=(_SEE, EARNING_READ),
        ),
        # opens nothing: it adds the amounts to visits somebody already reads
        PermissionSpec(
            code=EARNING_READ,
            description="See and change what an installer earns on a visit.",
            default_roles=("admin",),
        ),
        _right(REVIEW, "Review a finished visit by the company's points."),
        PermissionSpec(
            code=visit_share.READ_SCOPE,
            description="Read the list of work orders another application reads.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of visits.",
            default_roles=("admin",),
        ),
    ),
)

__all__ = ["module"]

offer_example(
    RuleExample(
        "work_orders.visit_done",
        "Visit completed: send a message",
        "visit",
        "status",
        "notice",
        event_value="completed",
        values=(
            ("subject", "Visit completed"),
            ("text", "The visit is completed. Please check what is left to do."),
        ),
    )
)
