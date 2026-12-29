"""Installable module declaration for the sales owner."""

from types import SimpleNamespace
from typing import Any, Final

from dotmac_customers import TIMELINE_POINT
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef, ModulePlane, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    PARTY_PERSON_CATALOG_V1,
    ROLE_RIGHTS_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT, WorkSource
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_party import OPENERS_POINT, Opener

from dotmac_sales.answered import CHAT_ANSWERS_POINT
from dotmac_sales.campaign_results import campaign_results
from dotmac_sales.coverage import COVERAGE_POINT, NOT_SAID, UNKNOWN
from dotmac_sales.customer_events import ORDERS as ORDER_EVENTS
from dotmac_sales.customer_events import QUOTES as QUOTE_EVENTS
from dotmac_sales.definitions import (
    LEAD,
    ORDER,
    QUOTE,
    RESELLER_LINK_POINT,
    RESELLER_UNLINKED_POINT,
    RESELLER_WOULD_SEE_POINT,
    SOLD_TO_POINT,
    wire,
)
from dotmac_sales.forecast import (
    EXPECTATION,
    EXPECTATION_LIST,
)
from dotmac_sales.forecast import SURFACE as EXPECTATION_SURFACE
from dotmac_sales.handover import (
    LINE_CANCELLED_EVENT,
    LINE_SOLD_EVENT,
    LINE_WORK_POINT,
    OPEN_ORDERS,
    ORDER_CANCELLED_EVENT,
    PLAN_CHOSEN_EVENT,
    QUOTES,
)
from dotmac_sales.held import line_held
from dotmac_sales.intake import (
    ADVERT_CAMPAIGN_POINT,
    ALL_RESOURCES,
    CHAT_ADVERT_POINT,
    CHAT_CONTACT_POINT,
    ENQUIRY,
    LINK_CAMPAIGN_POINT,
    REFERRAL_CAPTURE_POINT,
    REFERRAL_GOOD_POINT,
    REPLY_CAMPAIGN_POINT,
    RUNNING_CAMPAIGNS_POINT,
    made_from_conversation,
)
from dotmac_sales.measured import DATASETS, MEASURES, SEES_ALL
from dotmac_sales.models import SCHEMA, TENANT_TABLES, Lead
from dotmac_sales.ready_set import READY_SET_CONTRIBUTIONS
from dotmac_sales.reports import READY_REPORTS
from dotmac_sales.service import SERVICE_ADDRESS

#: The steps carried by this module's own commands.
_AUDITED = (
    "sales.quote.accepted_by_link",
    "sales.lead.made_customer",
    "sales.lead.made_customer_by_rule",
    "sales.lead.plan_chosen",
    "sales.lead.plan_choice_left",
    "sales.quote.accept_choice",
    "sales.quote.discount",
    "sales.quote.expired",
    "sales.quote.expire",
    "sales.order.payment_taken_back",
    "sales.order.fulfilled",
    "sales.lead.lost",
    "sales.lead.reopen",
    "sales.lead.take",
    "sales.lead.tell_when_served",
    "sales.lead.tell_when_served_ended",
    "sales.lead_enquiry.say_heard",
    "sales.lead_enquiry.agreed_to_offers",
    "sales.lead.give",
    "sales.quote.send",
    "sales.quote.accept",
    "sales.quote.agree",
    "sales.quote.reject",
    "sales.quote.back_to_draft",
    "sales.quote.type_vat",
    "sales.quote.vat_from_lines",
    "sales.order.charge",
    "sales.order.cancel",
    "sales.order.agree_tax",
    "sales.order.deliver_anyway",
    "sales.sales_order_line.cancel",
    "sales.sales_order_line.for_plan",
)


def _related(key: str, label: str, of: str, to: object, by: str) -> RelationSpec:
    return RelationSpec(
        key=key,
        label=LocalizedText(f"sales.relation.{key}", label),
        of=of,
        list_code=to.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter=by,
    )


#: Also what ``dotmac_sales.billed`` builds on.
#: The people of leads are seen by whoever reads leads.
_LEAD_OPENER: Final = Opener(
    "sales_lead",
    SCHEMA,
    "leads",
    "party_id",
    "status",
    ("won", "lost"),
    "sales.lead.read",
    "sales.lead.change",
)


def _asked_for(application: str) -> list[Any]:
    from dotmac_sales.lead_forms import lead_contract

    return [lead_contract(application)]


DECLARED: dict[str, Any] = {
    # lead forms of advert platforms, where the integrator is
    "links": (
        LinkRef("dotmac_sales.lead_forms:module", ("sales", "integration")),
        LinkRef(
            "dotmac_sales.signing_link:module",
            (
                "sales",
                "commercial_agreements",
                "customers",
                "document_rendering",
                "template_studio",
            ),
        ),
        # who the order of a sold project or visit was for
        LinkRef(
            "dotmac_sales.projects_sale_link:module",
            ("projects", "sales", "customers"),
        ),
        LinkRef(
            "dotmac_sales.work_orders_sale_link:module",
            ("work_orders", "sales", "customers"),
        ),
        # a leaver's open leads, for "To hand over"
        LinkRef("dotmac_sales.people_care_link:module", ("people", "sales")),
    ),
    "datasets": (*DATASETS, EXPECTATION),
    "lists": (EXPECTATION_LIST.spec,),
    "column_catalogues": (EXPECTATION_LIST.catalogue,),
    "web_surfaces": (EXPECTATION_SURFACE,),
    "contributions": (
        Contribution("integration.capability_contracts", Partner("sales", _asked_for)),
        *(Contribution(MEASURES_POINT, measure) for measure in MEASURES),
        Contribution(OPENERS_POINT, _LEAD_OPENER),
        Contribution("customers.address_uses", SERVICE_ADDRESS),
        Contribution(
            "inbox.made_from_conversation",
            Partner("sales.enquiries", SimpleNamespace(made=made_from_conversation)),
        ),
        Contribution(
            WORK_POINT,
            WorkSource(
                "sales.leads",
                model=Lead,
                holder="owner_id",
                statuses=("new", "contacted", "qualified", "proposal", "negotiation"),
                take="take",
            ),
        ),
        Contribution("customers.still_stands", Partner("sales.orders", OPEN_ORDERS)),
        Contribution(TIMELINE_POINT, Partner("sales.quotes", QUOTE_EVENTS)),
        Contribution(TIMELINE_POINT, Partner("sales.orders", ORDER_EVENTS)),
        Contribution("customers.ever_had", Partner("sales.quotes", QUOTES)),
        Contribution("work_orders.order_held", Partner("sales", line_held)),
        *(Contribution(REPORTS_POINT, report) for report in READY_REPORTS),
        *READY_SET_CONTRIBUTIONS,
        # what became of a campaign's enquiries
        Contribution("campaigns.results", Partner("sales", campaign_results)),
        # what may be told to an outside address: number and status only
        Contribution(
            "integration.told_outside",
            Partner("sales", {"order": {"number": "number", "status": "status"}}),
        ),
    ),
    "jobs": (
        JobSpec(
            code="untaken_lines",
            handler="dotmac_sales.messages:tell_untaken",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            mode="own_session",
            description="Tell a quote's owner of an agreed line nobody took.",
        ),
        JobSpec(
            code="inbox_answers",
            handler="dotmac_sales.answered:note_answers",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            description="Count answers sent from the Inbox as a lead's first contact.",
        ),
        JobSpec(
            code="expire_quotes",
            handler="dotmac_sales.jobs:expire_quotes",
            permissions=("sales.quote.expire",),
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
        ),
        JobSpec(
            code="mark_fulfilled",
            handler="dotmac_sales.paid:mark_fulfilled",
            plane=ModulePlane.TENANT,
            interval_seconds=600,
            mode="own_session",
        ),
        JobSpec(
            code="confirm_paid_orders",
            handler="dotmac_sales.paid:confirm_paid_orders",
            permissions=(
                "sales.order.paid",
                "sales.order.held",
                "sales.order.lapse",
            ),
            plane=ModulePlane.TENANT,
            interval_seconds=60,
            mode="own_session",
        ),
    ),
    "code": "sales",
    "keeps_money": True,
    "still_open": (
        OpenWork(
            "sales_orders",
            "status = 'waiting_payment'",
            "orders waiting for payment; ended by paying or cancelling them",
        ),
        OpenWork(
            "sales_orders",
            "status = 'confirmed' AND fulfilled_at IS NULL",
            "paid orders not yet delivered",
        ),
    ),
    "version": "0.1.0a2",
    "core": False,
    "dependencies": ("customers", "party", "template_studio"),
    "works_with": (
        "work_orders",
        "inbox",
        "reporting",
        "integration",
        "projects",
        "reseller_management",
        "staff_workspace",
        "workflow_runtime",
        "campaigns",
    ),
    "record_buttons": (
        RecordButton(
            "quote_the_lead",
            LocalizedText("sales.lead.new_quote", "New quote"),
            of="lead",
            list_code=QUOTE.kind.declared.spec.code,  # type: ignore[attr-defined]
            action="create",
            filter="lead_id",
        ),
        RecordButton(
            "make_lead",
            LocalizedText("sales.conversation.make_lead", "Make a lead"),
            of="conversation",
            list_code=ENQUIRY.kind.declared.spec.code,  # type: ignore[attr-defined]
            action="create",
            filter="conversation_ref",
        ),
    ),
    "short_code": "sales",
    "migration_prefix": "sa",
    "migration_branch": "sales",
    "tables": TENANT_TABLES,
    "outbox_event_types": (
        "sales.accepted-quote.v2",
        LINE_SOLD_EVENT,
        ORDER_CANCELLED_EVENT,
        LINE_CANCELLED_EVENT,
        PLAN_CHOSEN_EVENT,
    ),
    "requires": (
        TENANT_SCOPE_CATALOG_V1.name,
        ROLE_RIGHTS_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
    ),
    "audit_actions": _AUDITED,
    # the history's words for an entry no declared step writes
    "words": audit_words(
        {
            "sales.lead_enquiry.agreed_to_offers": "Agreed to offers",
            "sales.order.agree_tax": "Agreed the new total",
        }
    ),
    "permissions": (
        PermissionSpec(
            "sales.settings.read", "Read sales settings.", default_roles=("admin",)
        ),
        PermissionSpec(
            "sales.settings.manage", "Change sales settings.", default_roles=("admin",)
        ),
        PermissionSpec(
            "sales.lead.give",
            "Give a lead to someone; told of one nobody has.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            SEES_ALL,
            "See other people's sales figures",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "sales.quote.discount",
            "Give or remove the discount of a draft quote.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "sales.order.confirm",
            "Confirm an order without its payment; agree a total whose VAT changed",
            default_roles=("admin",),
        ),
        # changes what a customer is asked to pay: nobody has it until given
        *(
            PermissionSpec(right, label, held_by_nobody=True)
            for right, label in (
                ("sales.quote.agree", "The customer's own acceptance; not for staff"),
                ("sales.quote.expire", "The daily run's expiry; not for staff"),
                (
                    "sales.quote.accept_choice",
                    "A visitor's chosen plan, taken by the job; not for staff",
                ),
                ("sales.lead.tell", "The daily run's served notice; not for staff"),
                ("sales.order.paid", "Confirmed by its payment; not for staff"),
                ("sales.order.held", "Waits again for money; not for staff"),
                ("sales.order.lapse", "Ended unpaid; not for staff"),
                ("sales.quote.type_vat", "Type the VAT of a quote by hand"),
                ("sales.quote.vat_from_lines", "Put a quote back on the VAT rate"),
            )
        ),
    ),
    "extension_points": (
        ExtensionPoint(
            COVERAGE_POINT,
            Partner,
            # going on is right here: what asked still gets done
            asks=tuple(
                Ask(
                    call,
                    when="save",
                    fails="leave_out",
                    instead=(UNKNOWN, NOT_SAID),
                )
                for call in ("answer", "answer_at")
            ),
        ),
        ExtensionPoint(
            CHAT_ADVERT_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            SOLD_TO_POINT,
            Partner,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        # "save": each is also asked within the press on an order
        ExtensionPoint(
            RESELLER_UNLINKED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:sales.order"),),
        ),
        # the giver asks its own right before it names the reseller
        ExtensionPoint(
            RESELLER_WOULD_SEE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="own_right"),),
        ),
        ExtensionPoint(
            RESELLER_LINK_POINT,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            CHAT_ANSWERS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(
            CHAT_CONTACT_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            REPLY_CAMPAIGN_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            ADVERT_CAMPAIGN_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            LINK_CAMPAIGN_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            REFERRAL_CAPTURE_POINT,
            Partner,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            REFERRAL_GOOD_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            RUNNING_CAMPAIGNS_POINT,
            Partner,
            asks=(Ask("target", when="save"),),
            shown_by="sales.lead_enquiry",
        ),
        ExtensionPoint(
            LINE_WORK_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(
                *(
                    Ask(call, when="save")
                    for call in (
                        "bills_itself",
                        "coverage_check",
                        "state",
                        "why_not",
                        "delivery",
                        "started",
                        "running",
                        "would_refuse",
                        "staff_plans",
                        "for_line",
                        "quote_line_note",
                        "staff_goods",
                        "goods_name",
                        "heard_on",
                    )
                ),
                *(
                    Ask(call, when="save", writes=True)
                    for call in ("hold", "release", "end_on", "let_go")
                ),
            ),
        ),
    ),
    # Said here once: what a customer and a quote show of Sales.
    "relations": (
        _related("enquiries", "Enquiries", "lead", ENQUIRY, "lead_id"),
        _related("lead_quotes", "Quotes", "lead", QUOTE, "lead_id"),
        _related(
            "lead_enquiries",
            "Lead enquiries",
            "conversation",
            ENQUIRY,
            "conversation_ref",
        ),
        _related(
            "campaign_enquiries",
            "Enquiries",
            "marketing_campaign",
            ENQUIRY,
            "campaign_id",
        ),
        _related("leads", "Leads", "customer", LEAD, "customer"),
        _related("quotes", "Quotes", "customer", QUOTE, "customer"),
        _related("orders", "Sales orders", "customer", ORDER, "customer"),
        _related("order", "Sales order", "quote", ORDER, "quote_id"),
    ),
    "setting_domains": ("sales",),
    "settings_pages": (
        SettingsPageSpec(
            code="sales.general",
            title=LocalizedText("sales.settings", "Sales"),
            group="sales",
            fields=(
                SettingsField(
                    "sales",
                    "lead_dedup",
                    "switch",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "customer_requests",
                    "switch",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "public_asks_address",
                    "switch",
                    section="public",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "public_coverage_answer",
                    "switch",
                    section="public",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "public_asks_heard",
                    "switch",
                    section="public",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "public_answers_a_day",
                    "number",
                    section="public",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "tell_kept_months",
                    "number",
                    section="public",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "order_tax_category",
                    "text",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "sign_reminder_days",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "close_open_orders",
                    "choice",
                    section="leads",
                    checks=(("customers.manage",),),
                    guards=True,
                ),
                SettingsField(
                    "sales",
                    "order_pay_percent",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "order_unpaid_days",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "order_hold_unknown_coverage",
                    "switch",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "order_how_to_pay",
                    "text",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "lead_quiet_days",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "lost_withdraws_quotes",
                    "switch",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "inbox_answer_counts",
                    "switch",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "inbox_answer_days",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "untaken_tell_days",
                    "number",
                    section="leads",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "confirm_every_yes",
                    "switch",
                    section="yes",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "ask_to_confirm_yes",
                    "switch",
                    section="yes",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "yes_ask_days",
                    "number",
                    section="yes",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "yes_asks_a_day",
                    "number",
                    section="yes",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "yes_asks_a_visitor",
                    "number",
                    section="yes",
                    checks=(),
                ),
                SettingsField(
                    "sales",
                    "rule_accounts_a_day",
                    "number",
                    section="rules",
                    checks=(),
                ),
            ),
            sections=(
                SettingsSection(
                    "rules", LocalizedText("sales.settings.rules", "Rules")
                ),
                SettingsSection(
                    "leads", LocalizedText("sales.settings.leads", "Leads and orders")
                ),
                SettingsSection(
                    "public",
                    LocalizedText("sales.settings.public", "Public lead forms"),
                ),
                SettingsSection(
                    "yes",
                    LocalizedText("sales.settings.yes", "Consent given on a form"),
                ),
            ),
            search=("lead", "order"),
            read="sales.settings.read",
            manage="sales.settings.manage",
        ),
    ),
    "settings_groups": (
        SettingsGroup(
            "sales", LocalizedText("sales.settings.group", "Sales"), order=30
        ),
    ),
}
module = module_manifest(*ALL_RESOURCES, **DECLARED)
wire(module)

__all__ = ["DECLARED", "module"]

# the words this module's history lines are written under, and their records
history_word("sales.lead", "lead")
history_word("sales.order", "order")
history_word("sales.quote", "quote")
