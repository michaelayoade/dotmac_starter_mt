"""What subscriptions declares in every composition: plans, agreements, terms,
steps, pages, figures and the jobs that neither ask, credit nor answer money.

No app lists this file's ``base`` itself. `manifest` adds what charges (money
flows needed); `charged_elsewhere` is the composition without it. Nothing here
loads money flows or billing, and no job here holds a right of theirs: a
composition without them must still start."""

from dataclasses import replace
from typing import Final

from dotmac_customers import EVER_HAD_POINT, Named
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec, TaskSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    PLACES_V1,
    REGIONS_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.public_probes import ReadinessCheck
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.report_declarations import LAYOUT_EXAMPLES_POINT, REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_subscriptions import (
    figures,
    movements,
    next_period,  # noqa: F401  (binds what a press of "pay ahead" does)
    reports,
    subscribers,
)
from dotmac_subscriptions.account_holds import RUNNING
from dotmac_subscriptions.actions import (
    OWN_PAUSE_EVENT,
    TAKE_OVER_POINT,
    contract_ports_bound,
    wire,
)
from dotmac_subscriptions.bill_on import BILLED_ON_EVENT
from dotmac_subscriptions.change_over_health import CHANGE_OVER, UNASKED_USE_POINT
from dotmac_subscriptions.contract_end import LEAVING_REASONS
from dotmac_subscriptions.definitions import (
    ACTIVATE,
    BILL_ON_RIGHT,
    BUY_AHEAD_RIGHT,
    CANCEL,
    KEEP_ON_RIGHT,
    OPENING_RIGHT,
    PLAN_PRICE,
    PRICE_APPLY_RUNNING,
    SAY_CHARGED_RIGHT,
    SUSPEND,
    TAKE_OVER_RIGHT,
)
from dotmac_subscriptions.handover import HANDED_OVER_EVENT
from dotmac_subscriptions.handover_checks import USE_OF_SERVICE_POINT
from dotmac_subscriptions.jobs import CheckNextPeriodArgs
from dotmac_subscriptions.kept_on import NEVER_BY_ITSELF
from dotmac_subscriptions.models import (
    PLATFORM_TABLES,
    TENANT_TABLES,
    PlanOnlyFor,
    SubscriptionContract,
)
from dotmac_subscriptions.money import ACCOUNT_CLOSED_POINT, MONEY_POINT
from dotmac_subscriptions.pages import (
    CHARGE_MODEL,
    CUSTOMER_STOPPED,
    PLAN_SOURCE,
    RESOURCES,
    SALE_SOURCE,
    STOPPED_ACCOUNTS_POINT,
)
from dotmac_subscriptions.plan_change import PLAN_CHANGED_EVENT
from dotmac_subscriptions.plan_partner import PLANS
from dotmac_subscriptions.plans import SERVICE_PLANS
from dotmac_subscriptions.risk import ENDING
from dotmac_subscriptions.rows import (
    BOUNCE_DEALT_EVENT,
    NOTHING_MORE_EVENT,
    ONE_TIME_EVENT,
    PAID_DAYS_MOVED_EVENT,
    RUNNING_SOURCE,
    STOP_UNREACHED_EVENT,
    UNPAID_PERIOD_EVENT,
)
from dotmac_subscriptions.services_partner import ForServices
from dotmac_subscriptions.sold import (
    LINE_CANCELLED,
    LINE_SOLD,
    LINE_WORK,
    ORDER_CANCELLED,
)
from dotmac_subscriptions.status_events import STATUS_EVENT
from dotmac_subscriptions.work import LEFT_WORK, UNREACHED_WORK

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(
    ["price.carried_is_agreed", "price.contract_holds", "price.notice_days"]
)

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "handover.own_by_another": (("subscriptions.charged_elsewhere.say",),),
    "month.not_billed": (("accounting.period.close",),),
    "price.carried_is_agreed": (("subscriptions.price.apply_running",),),
    "price.contract_holds": (("subscriptions.price.apply_running",),),
    "price.notice_days": (("subscriptions.price.apply_running",),),
    "run.lookback_days": (),
    "run.invoice_waiting": (),
    "count.from": (),
    "end.notice_days": (),
    "end.notice_enforced": (),
    "add_on.on_after_payment": (),
    "setup.never_ran": (),
    "take_over.allowed": (),
    "handover.allowed": (),
    "take_over.days_before_active": (),
    "upgrade.lapse_days": (),
    "upgrade.late_payment_days": (),
    "sold.invoice_every": (),
    "sold.billed": (),
    "plan.speed_kinds": (),
    "sold.tax_category": (),
    "plan.sold_in_enforced": (),
    "pause.max_days": (),
    "pause.max_per_year": (),
    "pause.days_between": (),
    "pause.charged": (),
    "pause.moves_paid_days": (),
    "prepaid.warn_days": (),
    "prepaid.after_days": (),
    "prepaid.buy_ahead": (),
    "prepaid.unreached_days": (),
    "prepaid.unreached_roles": (),
    "discount.notice_days": (),
    "end.notice_roles": (),
    "change.same_family": (),
    "change.same_sold_to": (),
    "price.tell_lower": (),
    "leaving.lost_after_days": (),
    "leaving.waiting_days": (),
    "leaving.unpaid_days": (),
    "subscribers.count_running": (),
    "subscribers.count_paused": (),
    "subscribers.count_suspended": (),
}

_CUSTOMERS = "customer_catalog.v1"
_ACTIONS = names_of("subscriptions", SubscriptionContract)

SETTINGS_RIGHT = "subscriptions.settings.manage"
_TITLE = LocalizedText("subscriptions.settings", "Subscriptions")
_SECTIONS = tuple(
    (code, LocalizedText(f"subscriptions.settings_{code}", said))
    for code, said in (
        ("charging", "Charging"),
        ("sold", "Sold plans"),
        ("pause", "Pauses"),
        ("notices", "Announcements"),
        ("changing", "Changing plans"),
        ("leaving", "Customers leaving"),
        ("subscribers", "Who counts as a subscriber"),
    )
)
_FIELDS = (
    ("charging", "run.lookback_days", "number"),
    ("charging", "run.invoice_waiting", "switch"),
    ("charging", "month.not_billed", "choice"),
    ("charging", "count.from", "choice"),
    ("changing", "end.notice_days", "number"),
    ("changing", "end.notice_enforced", "switch"),
    ("changing", "add_on.on_after_payment", "switch"),
    ("changing", "setup.never_ran", "choice"),
    ("charging", "take_over.allowed", "switch"),
    ("charging", "handover.allowed", "switch"),
    ("charging", "handover.own_by_another", "switch"),
    ("charging", "take_over.days_before_active", "number"),
    ("charging", "upgrade.lapse_days", "number"),
    ("charging", "upgrade.late_payment_days", "number"),
    ("sold", "sold.invoice_every", "choice"),
    ("sold", "sold.billed", "choice"),
    ("sold", "plan.speed_kinds", "text"),
    ("sold", "sold.tax_category", "text"),
    ("sold", "plan.sold_in_enforced", "switch"),
    ("pause", "pause.max_days", "number"),
    ("pause", "pause.max_per_year", "number"),
    ("pause", "pause.days_between", "number"),
    ("pause", "pause.charged", "switch"),
    ("pause", "pause.moves_paid_days", "switch"),
    ("notices", "prepaid.warn_days", "number"),
    ("notices", "prepaid.after_days", "number"),
    ("notices", "prepaid.buy_ahead", "switch"),
    ("notices", "prepaid.unreached_days", "number"),
    ("notices", "prepaid.unreached_roles", "text"),
    ("notices", "discount.notice_days", "number"),
    ("notices", "end.notice_roles", "text"),
    ("changing", "change.same_family", "switch"),
    ("changing", "change.same_sold_to", "switch"),
    ("changing", "price.notice_days", "number"),
    ("changing", "price.tell_lower", "switch"),
    ("changing", "price.contract_holds", "switch"),
    ("changing", "price.carried_is_agreed", "switch"),
    ("leaving", "leaving.lost_after_days", "number"),
    ("leaving", "leaving.waiting_days", "number"),
    ("leaving", "leaving.unpaid_days", "number"),
    ("subscribers", "subscribers.count_running", "switch"),
    ("subscribers", "subscribers.count_paused", "switch"),
    ("subscribers", "subscribers.count_suspended", "switch"),
)
_WORDS = (_TITLE, *(title for _code, title in _SECTIONS))

_declared = module_manifest(
    *RESOURCES,
    *movements.RESOURCES,
    links=(
        LinkRef(
            "dotmac_subscriptions.agreements_link:module",
            ("subscriptions", "commercial_agreements"),
        ),
        LinkRef(
            "dotmac_subscriptions.campaign_dates_link:module",
            ("subscriptions", "customers", "party"),
        ),
    ),
    code="subscriptions",
    keeps_money=True,
    # Subscriptions themselves are counted by their running statuses.
    still_open=(
        OpenWork(
            "recurring_charge_occurrences",
            "state IN ('scheduled', 'due', 'pending_validity')",
            "charges not yet billed",
        ),
        OpenWork(
            "platform_recurring_charge_occurrences",
            "state IN ('scheduled', 'due', 'pending_validity')",
            "charges not yet billed",
        ),
        OpenWork(
            "platform_subscription_contract_versions",
            "state = 'effective'",
            "platform subscriptions in force; ended by ending the contract",
        ),
        OpenWork(
            "subscription_price_changes",
            "state = 'planned'",
            "price changes planned; ended by applying or taking them back",
        ),
        OpenWork(
            "subscription_plan_changes",
            "state = 'waiting'",
            "plan changes waiting for money",
        ),
    ),
    version="0.1.0a4",
    core=False,
    short_code="subscriptions",
    migration_prefix="su",
    migration_branch="subscriptions",
    # every subscription is a customer's
    dependencies=("customers", "durable_timers", "template_studio"),
    setting_domains=("subscriptions",),
    words=_WORDS,
    health_sections=(CHANGE_OVER,),
    settings_groups=(SettingsGroup("subscriptions", _TITLE, order=57),),
    settings_pages=(
        SettingsPageSpec(
            code="subscriptions.rules",
            title=_TITLE,
            group="subscriptions",
            fields=tuple(
                SettingsField(
                    "subscriptions",
                    key,
                    widget,
                    section=section,
                    checks=_SETTING_CHECKS.get(key),
                    guards=key in _GUARDED,
                )
                for section, key, widget in _FIELDS
            ),
            sections=tuple(SettingsSection(code, title) for code, title in _SECTIONS),
            read=SETTINGS_RIGHT,
            manage=SETTINGS_RIGHT,
        ),
    ),
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    requires=(MODULE_DATABASE_ROLES_V1.name, IDEMPOTENCY_LEDGER_V1.name),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name, OUTBOX_RELAY_V1.name),
    outbox_event_types=(STATUS_EVENT,),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    permissions=(
        PermissionSpec(
            code=movements.READ,
            description="Open the list of customers gained and lost; its lines "
            "also ask the right to see who left and why.",
            default_roles=("supervisor", "admin"),
        ),
        PermissionSpec(
            code=SETTINGS_RIGHT,
            description="See and change the settings of subscriptions.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=KEEP_ON_RIGHT,
            description="Say whether one service is stopped for money.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=BILL_ON_RIGHT,
            description="Say from which day a service left waiting is billed again.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=BUY_AHEAD_RIGHT,
            description="Set a customer's money aside for their next period, "
            "and take it back.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=TAKE_OVER_RIGHT,
            description="Move a service to another customer.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=PLAN_PRICE,
            description="Set or change what a plan or a service costs.",
            default_roles=("admin",),
        ),
        # one press can start money for many services: given by name only
        PermissionSpec(
            code=OPENING_RIGHT,
            description="Load running services from a file when the company moves in.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            code=SAY_CHARGED_RIGHT,
            description="Say who charges a service: hand it over to charging "
            "here, or to another system.",
            default_roles=("admin",),
            sensitive=True,
        ),
        # money that starts moving: held by nobody until somebody is given it
        PermissionSpec(
            code=PRICE_APPLY_RUNNING,
            description="Give a new price to customers who already have the plan.",
            held_by_nobody=True,
        ),
    ),
    commands=_ACTIONS,
    charge_models=(CHARGE_MODEL,),
    obligation_sources=(PLAN_SOURCE, SALE_SOURCE, RUNNING_SOURCE),
    choice_says=(CUSTOMER_STOPPED,),
    # The application takes no traffic until it has bound what contracts need.
    extension_points=(
        # whoever charges; with nobody: no accounts, nothing off for money
        ExtensionPoint(MONEY_POINT, Partner, single=True, absent=Absence.LEFT_OUT),
        # use a module has worked out and not asked for, also while it is off
        ExtensionPoint(
            UNASKED_USE_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            # on the health page and, in the press's save, before the last
            # handover: sentences and counts, nothing written
            asks=(
                Ask("target", when="save", shown="asker:subscriptions.subscription"),
            ),
        ),
        # one service's use, before it is handed away; also while its module is off
        ExtensionPoint(
            USE_OF_SERVICE_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            # asked in the handover's save: sentences and a day, nothing written
            asks=(
                Ask("open", when="save", shown="asker:subscriptions.subscription"),
                Ask(
                    "charged_up_to",
                    when="save",
                    shown="asker:subscriptions.subscription",
                ),
            ),
        ),
        # a check of a module that is off still counts
        ExtensionPoint(
            ACCOUNT_CLOSED_POINT,
            Check,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ask", when="save"),),
        ),
        ExtensionPoint(
            TAKE_OVER_POINT,
            Partner,
            asks=(
                Ask("preview", when="page"),
                Ask("carry", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            STOPPED_ACCOUNTS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who sees: unsaid; "stopped" is said beside the account
            asks=(Ask("stopped", when="page"),),
        ),
        # asked also while services is switched off: its dated lines still say
        ExtensionPoint(
            subscribers.STATES_POINT,
            Partner,
            single=True,
            absent=Absence.STILL_ASKED,
            # who sees: unsaid; a service's state is counted in the report
            asks=(Ask("target", when="page"),),
        ),
    ),
    readiness_checks=(
        ReadinessCheck("subscriptions.contract_ports", contract_ports_bound),
    ),
    audit_actions=(
        *_ACTIONS,
        OWN_PAUSE_EVENT,
        PAID_DAYS_MOVED_EVENT,
        PLAN_CHANGED_EVENT,
        BILLED_ON_EVENT,
        HANDED_OVER_EVENT,
        BOUNCE_DEALT_EVENT,
        STOP_UNREACHED_EVENT,
        UNPAID_PERIOD_EVENT,
        ONE_TIME_EVENT,
        NOTHING_MORE_EVENT,
    ),
    # A sold plan line starts its subscription, where sales is composed.
    works_with=(
        "billing",
        # its action "Nothing more is billed" is there only with it
        "money_flows",
        "sales",
        "service_changes",
        "collections",
        "accounting",
        "reporting",
        "services",
        "staff_workspace",
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type=LINE_SOLD,
            name="subscriptions.line_sold",
            handler="dotmac_subscriptions.sold:line_sold",
            # sales bills what nobody takes while this module is off
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type=LINE_CANCELLED,
            name="subscriptions.line_cancelled",
            handler="dotmac_subscriptions.sold:line_cancelled",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type=ORDER_CANCELLED,
            name="subscriptions.order_cancelled",
            handler="dotmac_subscriptions.sold:order_cancelled",
            after_absence="nothing",
        ),
    ),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "subscriptions.contracts",
                Named("Subscriptions", SubscriptionContract.customer_id),
            ),
        ),
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "subscriptions.plan_only_for",
                Named("Plans only for this customer", PlanOnlyFor.customer_id),
            ),
        ),
        Contribution("customers.risk_facts", Partner("subscriptions.ending", ENDING)),
        Contribution(
            "customers.service_plans",
            Partner("subscriptions", SERVICE_PLANS),
            lets_see=LetsSee(
                ("subscriptions.plan.name",),
                "Customers keeps it as part of its own list.",
                kept=True,
            ),
        ),
        *(Contribution(REPORTS_POINT, report) for report in movements.REPORTS),
        *(Contribution(MEASURES_POINT, measure) for measure in figures.MEASURES),
        *(Contribution(REPORTS_POINT, report) for report in reports.REPORTS),
        *(Contribution(MEASURES_POINT, measure) for measure in reports.MEASURES),
        *(Contribution(MEASURES_POINT, one) for one in subscribers.MEASURES),
        *(Contribution(REPORTS_POINT, one) for one in subscribers.REPORTS),
        *(Contribution(LAYOUT_EXAMPLES_POINT, one) for one in subscribers.LAYOUTS),
        # where services is composed it reads subscriptions from here
        Contribution("services.subscriptions", Partner("subscriptions", ForServices())),
        Contribution(WORK_POINT, LEFT_WORK),
        Contribution(WORK_POINT, UNREACHED_WORK),
        Contribution(
            "customers.leaving_reasons", Partner("subscriptions", LEAVING_REASONS)
        ),
        Contribution("billing.account_holds", Partner("subscriptions", RUNNING)),
        Contribution("sales.line_work", Partner("subscriptions", LINE_WORK)),
        Contribution("service_changes.plans", Partner("subscriptions", PLANS)),
        Contribution(
            "collections.never_by_itself",
            Partner("subscriptions", NEVER_BY_ITSELF),
        ),
    ),
    datasets=(*figures.DATASETS, *reports.DATASETS, *subscribers.DATASETS),
    relations=(
        RelationSpec(
            key="movements",
            label=LocalizedText("subscriptions.movement.of_customer", "Came and went"),
            of="customer",
            list_code="subscriptions.movement",
            filter="customer_id",
        ),
    ),
    jobs=(
        JobSpec(
            code="movements",
            handler="dotmac_subscriptions.movements:job",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            description="Count the customers gained and lost.",
        ),
        JobSpec(
            code="planned_steps",
            handler="dotmac_subscriptions.jobs:planned_steps",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            # ending a service gives back what was paid ahead
            permissions=(CANCEL, SUSPEND),
            description="End or suspend services on their planned day.",
        ),
        JobSpec(
            code="end_pauses",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_subscriptions.jobs:end_pauses",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            permissions=(ACTIVATE,),
            description="Resume services whose pause is over.",
        ),
        JobSpec(
            code="expire_subscriptions",
            handler="dotmac_subscriptions.jobs:expire_subscriptions",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            permissions=(CANCEL,),
            description="End services whose fixed contract is over.",
        ),
    ),
    tasks=(
        TaskSpec(
            code="check_next_period",
            handler="dotmac_subscriptions.jobs:check_next_period",
            args_model=CheckNextPeriodArgs,
            safe_to_repeat=True,  # a record is given back once
            permissions=(),
            description="Give back what was paid ahead where it can't be used.",
        ),
    ),
)
# The customer key and the region one are for the organisation's plane alone.
_TENANTS: Final = (_CUSTOMERS, REGIONS_V1.name, PLACES_V1.name)
base = replace(
    _declared,
    requires=tuple(n for n in _declared.requires if n not in _TENANTS),
    tenant_requires=(*_declared.tenant_requires, *_TENANTS),
    # a customer adds an add-on: subscriptions' side of the link is its own file
    links=(
        *_declared.links,
        LinkRef(
            "dotmac_subscriptions.portal_add_ons:module",
            ("service_changes", "subscriptions"),
        ),
    ),
)
# Once in a process: a press carried by its module's function can't be wired
# again. What a command reads of its module (code, tables, money tables, locks)
# is the same in every composition.
wire(base)

__all__ = ["SETTINGS_RIGHT", "base"]
