"""Installable-module declaration for customer accounts."""

from dataclasses import replace
from typing import Any

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDENTITY_ADMIN_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    PLACES_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.public_routes import PublicRouter
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import (
    CUSTOMER,
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_party import (
    CHANGED_POINT,
    CONTACT_ENDED_POINT,
    MERGED_POINT,
    OPENERS_POINT,
    RENAMED_POINT,
    RETIRING_POINT,
    ContactChanged,
    ContactEnded,
    Merged,
    Renamed,
    Retiring,
)

from dotmac_customers import (
    deletion,
    figures,
    found_by,
    invite,
    legal,
    messaging,
    name_change,
    offline,
    pays_for,
    place_changes,
    points,
    portal_people,
    retention,
    risk,
    standing,
    timeline,
)
from dotmac_customers import prerequisites as _prerequisites  # noqa: F401
from dotmac_customers import standard as _standard  # noqa: F401 -- its series
from dotmac_customers.addresses import add_unchecked
from dotmac_customers.capability_contracts import CONTRACTS as _ASKS
from dotmac_customers.commands import AUDIT_ACTIONS
from dotmac_customers.contacts import (
    company_contact_ended,
    merge_portal,
    rights_lacked,
    stop_for_party,
)
from dotmac_customers.invoice_details import PARTNER as CUSTOMER_DETAILS
from dotmac_customers.lists import CATALOGUE, FIGURES, LIST_SPEC
from dotmac_customers.models import CLOSE_UNUSED_RIGHT, TENANT_TABLES
from dotmac_customers.money_people import MONEY_PEOPLE, marked_contacts
from dotmac_customers.network_control_partner import account_name
from dotmac_customers.openers import CONTACT_OPENER, CUSTOMER_OPENER, follow_name
from dotmac_customers.pages import DATASETS, KINDS
from dotmac_customers.pages import WORDS as PAGE_WORDS
from dotmac_customers.pages import router as pages_router
from dotmac_customers.pays_for import PAYERS
from dotmac_customers.records import CUSTOMER_RECORD, FACTS_CATALOGUE, HISTORY_WORDS
from dotmac_customers.resource import ACCOUNT, IMPORT, TOLD_OUTSIDE
from dotmac_customers.service import account_number_of
from dotmac_customers.web import router as web_router

_TITLE = LocalizedText("customers.settings", "Customers")

_DECLARED: dict[str, Any] = {
    "words": (
        LocalizedText("customers.module_name", "Customers"),
        *HISTORY_WORDS.values(),
        LocalizedText("audit.customer_account", "Customer"),
        *PAGE_WORDS,
    ),
    "code": "customers",
    "works_with": (
        "billing",
        "money_flows",
        "collections",
        "integration",
        "network_control",
        "network_access",
        "service_changes",
        "campaigns",
    ),
    "settings_exempt": (
        SettingsExempt("wording", "customers.words", "words_page"),
        # A person's own column choice for the list.
        SettingsExempt("wording", "customers.list.columns", "person_choice"),
        SettingsExempt("wording", "customers.record.columns", "person_choice"),
    ),
    "version": "0.1.0a5",
    "dependencies": ("party",),
    "core": False,
    "short_code": "customers",
    "migration_prefix": "cu",
    "migration_branch": "customers",
    "tables": TENANT_TABLES,
    "platform_tables": (),
    "requires": (
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        IDENTITY_ADMIN_V1.name,
        TENANT_SETTINGS_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        PLACES_V1.name,
    ),
    "extension_points": (
        ExtensionPoint(
            points.CAMPAIGNS_POINT,
            points.CampaignRoad,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("add", when="save", writes=True, shown="nothing"),
                Ask("of", when="page", shown="own_right"),
            ),
        ),
        ExtensionPoint(
            points.MARKS_POINT,
            points.MarkKind,
            asks=(),
        ),
        ExtensionPoint(
            points.ADDRESS_USES_POINT,
            points.AddressUse,
            asks=(),
            shown="asker:customers.address",
        ),
        ExtensionPoint(
            points.STATUS_CONDITIONS_POINT,
            points.StatusCondition,
            absent=Absence.STILL_ASKED,
            asks=(Ask("check", when="save"),),
        ),
        ExtensionPoint(
            points.ADDRESS_CONDITIONS_POINT,
            points.AddressCondition,
            absent=Absence.STILL_ASKED,
            asks=(Ask("check", when="save"),),
        ),
        # a pair (audience, the accounts a person reaches); nobody: none
        ExtensionPoint(
            points.PORTAL_ACCOUNTS_POINT,
            Partner,
            # ids that narrow what an outside person reaches
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            points.PORTAL_KEPT_POINT,
            Partner,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            points.COVERAGE_POINT,
            Partner,
            # one word about a pin, no record of the answerer's
            asks=(Ask("answer", when="page", shown="asker:customers.address"),),
        ),
        ExtensionPoint(
            points.LEAVING_POINT,
            Partner,
            # `why_left` asks the entry's right
            asks=(Ask("reasons", when="page", shown="own_right"),),
        ),
        ExtensionPoint(
            found_by.SEARCH_KEYS_POINT,
            Partner,
            asks=(Ask("find", when="page", shown="own_right"),),
            names={"right": "right"},
        ),
        ExtensionPoint(
            timeline.TIMELINE_POINT,
            Partner,
            asks=(Ask("moments", when="page", shown="own_right"),),
        ),
        # worked out for "Accept" and again at the press, under the entry's right
        ExtensionPoint(
            place_changes.HANGS_POINT,
            Partner,
            asks=(Ask("lines", when="save", shown="own_right"),),
            names={"right": "right"},
        ),
        ExtensionPoint(
            place_changes.VISIT_GATE_POINT,
            Partner,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            points.POINT_FINDER,
            Partner,
            asks=(
                Ask("ready", when="save", shown="nothing"),
                Ask(
                    "admit",
                    when="save",
                    writes=True,
                    shown="nothing",
                    refusals=(points.TooManyLookups,),
                ),
            ),
        ),
        ExtensionPoint(
            standing.STANDING_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("open_in", when="save", shown="own_right"),),
        ),
        ExtensionPoint(
            standing.EVER_HAD_POINT,
            Partner,
            # what a module once held is still there while it is off
            absent=Absence.STILL_ASKED,
            # the kind's own name in the reason, never a record
            asks=(Ask("ever_in", when="job", shown="nothing"),),
        ),
    ),
    "contributions": (
        Contribution(
            "network_control.holder_name",
            Partner("customers", account_name),
            lets_see=LetsSee(
                ("customers.customer.display_name",),
                "Who resets a device sees whom it hits.",
            ),
        ),
        Contribution("billing.customer_details", CUSTOMER_DETAILS),
        Contribution("billing.paying_for", Partner("customers", PAYERS)),
        Contribution("service_changes.addresses", Partner("customers", add_unchecked)),
        Contribution(
            "network_access.customer_numbers",
            Partner("customers", account_number_of),
            lets_see=LetsSee(
                ("customers.customer.account_number",),
                "Network access keeps it as part of its own list.",
                kept=True,
            ),
        ),
        Contribution(
            points.PORTAL_ACCOUNTS_POINT,
            Partner("customers.own", (CUSTOMER, points.own_accounts)),
        ),
        Contribution("integration.told_outside", Partner("customers", TOLD_OUTSIDE)),
        Contribution(OPENERS_POINT, CUSTOMER_OPENER),
        Contribution(OPENERS_POINT, CONTACT_OPENER),
        Contribution(CHANGED_POINT, ContactChanged("customers", stop_for_party)),
        Contribution(RENAMED_POINT, Renamed("customers", follow_name)),
        # portal access of two merged people goes over without adding up
        Contribution(
            MERGED_POINT,
            Merged("customers.portal_access", merge_portal, rights_lacked),
        ),
        Contribution(
            RETIRING_POINT, Retiring("customers.money", standing.money_of_party)
        ),
        Contribution(
            CONTACT_ENDED_POINT,
            ContactEnded("customers.portal_roles", company_contact_ended),
        ),
        Contribution(points.MARKS_POINT, points.TICKETS_VISITS),
        # template studio's point, by name: customers does not import it
        Contribution(
            "template_studio.people_contacts",
            Partner("customers", marked_contacts),
        ),
        Contribution(points.ADDRESS_USES_POINT, points.POST),
        *MONEY_PEOPLE,
    ),
    "web_surfaces": (
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router, pages_router),
            navigation=(
                WebNavItem(
                    code="customers.accounts",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=10,
                ),
                *(
                    WebNavItem(
                        code=kind.data.code,
                        region="primary",
                        label=None,
                        route_name=kind.declared.spec.route,
                        order=order,
                    )
                    for order, kind in zip((11, 12, 13), KINDS, strict=True)
                ),
            ),
            pages=(
                WebPage(
                    "list", LocalizedText("customers.page.list", "Customer accounts")
                ),
                WebPage("detail", LocalizedText("customers.page.detail", "Customer")),
                WebPage("edit", LocalizedText("customers.page.edit", "Edit customer")),
                *(
                    WebPage(
                        kind.declared.spec.route,
                        LocalizedText(f"{kind.data.code}.page", kind.data.label),
                    )
                    for kind in KINDS
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    "permissions": [
        PermissionSpec(
            code=CLOSE_UNUSED_RIGHT,
            description="A job closes an account that never had anything.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            code="customers.read",
            description="List, search and open customer accounts.",
            default_roles=("agent", "supervisor", "admin"),
        ),
        PermissionSpec(
            code="customers.manage",
            description="Open customers and change their name, profile and status.",
            default_roles=("supervisor", "admin"),
        ),
        PermissionSpec(
            code="customers.settings.read",
            description="See the customer settings.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="customers.settings.manage",
            description="Change the customer settings.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=legal.LEGAL,
            description="Write and publish the legal pages.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=legal.REPLACE,
            description="The daily run's replacing of terms; not for staff.",
            default_roles=(legal.REPLACE,),
            sensitive=True,
        ),
        PermissionSpec(
            code="customers.account.invite",
            description="Invite a customer to the portal.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="customers.account.signin",
            description="Sign a customer out everywhere, or withdraw their sign-in.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="customers.identity",
            description="Identity details of customers: birth date, gender, "
            "identity and tax number.",
            # a role nobody holds until an administrator gives it
            default_roles=("identity_officer",),
            sensitive=True,
        ),
        PermissionSpec(
            code="customers.reseller",
            description="Resellers see their own customers.",
            default_roles=("customers.reseller",),
            sensitive=True,
            audience="reseller",
        ),
        # held at the start by who may give or end a sign-in
        PermissionSpec(
            code=portal_people.GIVE,
            description="Say who of a company may see what in the portal.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            code="customers.export",
            description="Export the customer list.",
            default_roles=("supervisor", "admin"),
        ),
        PermissionSpec(
            code=IMPORT,
            description="Load customers from a file.",
            # held by nobody until an administrator gives it
            default_roles=(IMPORT,),
            sensitive=True,
        ),
    ],
    "audit_actions": [
        *AUDIT_ACTIONS,
        legal.AUDIT_PUBLISHED,
        legal.AUDIT_TAKEN_DOWN,
        pays_for.AUDIT_AGREED,
        pays_for.AUDIT_ENDED,
    ],
    "column_catalogues": (
        CATALOGUE,
        FACTS_CATALOGUE,
        *(kind.declared.catalogue for kind in KINDS),
    ),
    "datasets": (*DATASETS, ACCOUNT.data),
    "api_routers": (ACCOUNT.api,),
    "public_routes": (PublicRouter(router=legal.public_router),),
    "lists": (LIST_SPEC, *(kind.declared.spec for kind in KINDS)),
    "records": (CUSTOMER_RECORD,),
    "figures": FIGURES,
}

_DECLARED["relations"] = (
    *_DECLARED.get("relations", ()),
    RelationSpec(
        key="legal_acceptances",
        label=LocalizedText("customers.legal.of_customer", "Terms"),
        of="customer",
        list_code="customers.legal_acceptance",
        filter="account_id",
    ),
)
_DECLARED["relations"] = (
    *_DECLARED["relations"],
    RelationSpec(
        key="portal_roles",
        label=LocalizedText("customers.portal_role.of_customer", "Who may see what"),
        of="customer",
        list_code="customers.portal_role",
        filter="account_id",
    ),
)
_DECLARED["jobs"] = (
    JobSpec(
        code="customers.terms",
        handler="dotmac_customers.legal_jobs:ask_job",
        plane="tenant",
        interval_seconds=3600,
        description="Ask customers to accept the terms in force, and remind them.",
    ),
)
_DECLARED["setting_domains"] = ("customers",)
_DECLARED["link_purposes"] = (invite.CONFIRM, invite.CONFIRM_OWN)
_DECLARED["settings_groups"] = (SettingsGroup("customers", _TITLE, order=25),)
_DECLARED["settings_pages"] = (
    SettingsPageSpec(
        code="customers.terms",
        title=_TITLE,
        group="customers",
        fields=(
            SettingsField(
                "customers", "terms_reminder_days", "number", section="terms", checks=()
            ),
            SettingsField(
                "customers",
                "close_portal_roles",
                "choice",
                section="close",
                checks=(("customers.manage",),),
                guards=True,
            ),
            SettingsField(
                "customers",
                "close_pays_for",
                "choice",
                section="close",
                checks=(("customers.manage",),),
                guards=True,
            ),
            SettingsField(
                "customers", "pays_for_others", "switch", section="paying", checks=()
            ),
            SettingsField(
                "customers",
                "pays_for_asks_waiting",
                "number",
                section="paying",
                checks=(),
            ),
            SettingsField(
                "customers",
                "pays_for_asks_a_day",
                "number",
                section="paying",
                checks=(),
            ),
            SettingsField(
                "customers",
                "pays_for_asks_of_one",
                "number",
                section="paying",
                checks=(),
            ),
            SettingsField(
                "customers", "pays_for_rest_days", "number", section="paying", checks=()
            ),
            SettingsField(
                "customers",
                "portal_invite_contacts",
                "switch",
                section="portal",
                checks=(),
            ),
            *(
                SettingsField(
                    "auth",
                    spec.key,
                    "switch" if spec.key.endswith("_fact") else "number",
                    section="portal",
                    checks=(),
                )
                for purpose in (invite.CONFIRM, invite.CONFIRM_OWN)
                for spec in purpose.settings()
            ),
        ),
        sections=(
            SettingsSection("portal", LocalizedText("customers.portal", "Portal")),
            SettingsSection("terms", LocalizedText("customers.terms", "Terms")),
            SettingsSection("close", LocalizedText("customers.close", "Closing")),
            SettingsSection(
                "paying", LocalizedText("customers.paying", "Paying for others")
            ),
        ),
        search=("terms", "reminder"),
        read="customers.settings.read",
        manage="customers.settings.manage",
    ),
)
# paying for others: the agreement, administrators at the start
_DECLARED["permissions"] += [
    PermissionSpec(
        code=pays_for.READ,
        description="See who pays for which customer.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        code=pays_for.CHANGE,
        description="Ask, agree and end that one customer pays for another.",
        default_roles=("admin",),
        opens=(pays_for.READ, pays_for.READ_PAYING),
    ),
    PermissionSpec(
        code=pays_for.READ_PAYING,
        description="See which customer numbers a payer asked to pay for.",
        default_roles=("admin",),
    ),
]
# a change of name a customer asks for: administrators at the start
_DECLARED["permissions"] += [
    PermissionSpec(
        code=name_change.READ,
        description="See the changes of name customers ask for.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        code=name_change.CHANGE,
        description="Accept or refuse a change of name a customer asks for.",
        default_roles=("admin",),
        opens=(name_change.READ,),
    ),
]
# asked by a customer; nothing is erased. Customer care receives and answers;
# the administrator reads
_DECLARED["permissions"] += [
    PermissionSpec(
        code=deletion.READ,
        description="See the customers who ask for their account to be deleted.",
        default_roles=("agent", "supervisor", "admin"),
    ),
    PermissionSpec(
        code=deletion.CHANGE,
        description="Answer a request to delete an account.",
        default_roles=("agent", "supervisor"),
        opens=(deletion.READ,),
    ),
]
# keeping customers: the case, its contacts and lists
_DECLARED["works_with"] = (*_DECLARED["works_with"], "reporting")
_DECLARED["permissions"] += [
    PermissionSpec(
        code=retention.READ,
        description="See retention cases, the contacts made and the lists.",
        default_roles=("agent", "supervisor", "admin"),
    ),
    PermissionSpec(
        code=retention.WORK,
        description="Open and work retention cases.",
        default_roles=("agent", "supervisor", "admin"),
        opens=(retention.READ,),
    ),
    PermissionSpec(
        code=retention.SETTINGS,
        description="Edit the reasons, outcomes and numbers of keeping customers.",
        default_roles=("supervisor", "admin"),
        opens=(retention.READ,),
    ),
]
_DECLARED["permissions"] += [
    PermissionSpec(
        code=right,
        description="See a list a retention case chooses from.",
        default_roles=("agent", "supervisor", "admin"),
    )
    for right in retention.LIST_RIGHTS
]
_DECLARED["relations"] = (
    *_DECLARED["relations"],
    RelationSpec(
        key="retention_cases",
        label=LocalizedText("customers.retention.of_customer", "Retention cases"),
        of="customer",
        list_code="customers.retention_case",
        filter="account_id",
    ),
    RelationSpec(
        key="retention_contacts",
        label=LocalizedText("customers.retention.contacts", "Contacts made"),
        of="retention_case",
        list_code="customers.retention_contact",
        filter="case_id",
    ),
)
_DECLARED["contributions"] = (
    *_DECLARED["contributions"],
    *(Contribution(REPORTS_POINT, report) for report in retention.REPORTS),
)
# customers at risk: facts other modules supply, and their numbers
_DECLARED["extension_points"] += (
    ExtensionPoint(
        risk.RISK_POINT,
        Partner,
        asks=(Ask("found", when="job"),),
        shown_by="customers.risk",
    ),
)
_DECLARED["permissions"] += [
    PermissionSpec(
        code=risk.READ,
        description="See which customers are at risk; each fact also asks its own "
        "module's right.",
        default_roles=("agent", "supervisor", "admin"),
    ),
]
_DECLARED["relations"] = (
    *_DECLARED["relations"],
    RelationSpec(
        key="risk_facts",
        label=LocalizedText("customers.risk.of_customer", "At risk"),
        of="customer",
        list_code="customers.risk",
        filter="account_id",
    ),
)
_DECLARED["contributions"] = (
    *_DECLARED["contributions"],
    *(Contribution(REPORTS_POINT, report) for report in risk.REPORTS),
)
_DECLARED["jobs"] = (
    *_DECLARED["jobs"],
    JobSpec(
        code="customers.risk",
        handler="dotmac_customers.risk:refresh_job",
        plane="tenant",
        interval_seconds=3600,
        description="Work out which customers are at risk and why.",
    ),
)
_DECLARED["settings_pages"] += (
    SettingsPageSpec(
        code="customers.keeping",
        title=LocalizedText("customers.keeping", "Keeping customers"),
        group="customers",
        fields=tuple(
            SettingsField("customers", spec.key, "number", section="risk")
            for spec in risk.NUMBERS.values()
        ),
        sections=(
            SettingsSection(
                "risk", LocalizedText("customers.keeping.risk", "Customers at risk")
            ),
        ),
        search=("risk", "churn", "offline"),
        read=retention.SETTINGS,
        manage=retention.SETTINGS,
    ),
)
# offline customers: supplied by whoever knows what should be connected
_DECLARED["works_with"] = (
    *_DECLARED["works_with"],
    "template_studio",
    "subscriptions",
    "services",
)
_DECLARED["extension_points"] += (
    ExtensionPoint(
        offline.OFFLINE_POINT,
        Partner,
        asks=(Ask("found", when="job"),),
        shown_by="customers.offline",
    ),
    ExtensionPoint(offline.PLANS_POINT, Partner, asks=(Ask("plans", when="job"),)),
)
_DECLARED["permissions"] += [
    PermissionSpec(
        code=offline.READ,
        description="See which customers are offline.",
        default_roles=("agent", "supervisor", "admin"),
    ),
]
_DECLARED["relations"] = (
    *_DECLARED["relations"],
    RelationSpec(
        key="offline_services",
        label=LocalizedText("customers.offline.of_customer", "Offline now"),
        of="customer",
        list_code="customers.offline",
        filter="account_id",
    ),
)
_DECLARED["contributions"] = (
    *_DECLARED["contributions"],
    Contribution(risk.RISK_POINT, Partner("customers.offline", offline.OFFLINE_FACT)),
    Contribution(NOTICE_DECLARATIONS_POINT, offline.DECLARATION),
    Contribution(MESSAGE_TEXTS_POINT, offline.TEXT),
    Contribution(NOTICE_DECLARATIONS_POINT, name_change.ASKED_NOTICE),
    Contribution(NOTICE_DECLARATIONS_POINT, name_change.ANSWERED_NOTICE),
    Contribution(NOTICE_DECLARATIONS_POINT, deletion.ASKED_NOTICE),
    Contribution(NOTICE_DECLARATIONS_POINT, deletion.ANSWERED_NOTICE),
    *(Contribution(MESSAGE_TEXTS_POINT, text) for text in deletion.TEXTS),
    *(Contribution(MESSAGE_TEXTS_POINT, text) for text in name_change.TEXTS),
    *(Contribution(REPORTS_POINT, report) for report in offline.REPORTS),
)
_DECLARED["jobs"] = (
    *_DECLARED["jobs"],
    JobSpec(
        code="customers.paying_for",
        handler="dotmac_customers.pays_for:link_job",
        plane="tenant",
        interval_seconds=300,
        description="Ask the customer a payer named whether they agree.",
    ),
    JobSpec(
        code="customers.offline",
        handler="dotmac_customers.offline:job",
        plane="tenant",
        interval_seconds=900,
        description="Read who is offline, and tell those due a message.",
    ),
)
_DECLARED["settings_pages"] += (
    SettingsPageSpec(
        code="customers.offline_message",
        title=LocalizedText("customers.offline_message", "Offline customers"),
        group="customers",
        fields=(
            SettingsField("customers", "offline_message_on", "switch", section="tell"),
            SettingsField(
                "customers", "offline_message_hours", "number", section="tell"
            ),
            SettingsField(
                "customers", "offline_message_every_days", "number", section="tell"
            ),
            SettingsField(
                "customers",
                "offline_message_not_after_days",
                "number",
                section="tell",
            ),
            SettingsField(
                "customers", "offline_message_most", "number", section="tell"
            ),
        ),
        sections=(
            SettingsSection(
                "tell", LocalizedText("customers.offline_message.tell", "Message")
            ),
        ),
        search=("offline",),
        read=retention.SETTINGS,
        manage=retention.SETTINGS,
    ),
)
# why they left (for whoever leads) and arrangements
_DECLARED["extension_points"] += (
    ExtensionPoint(
        retention.ARRANGEMENTS_POINT,
        Partner,
        asks=(Ask("of", when="save", shown="own_right"),),
    ),
)
_DECLARED["permissions"] += [
    PermissionSpec(
        code=retention.LEAVING_READ,
        description="See who left and why.",
        default_roles=("supervisor", "admin"),
    ),
]
# what keeping customers is measured by, where reporting is loaded
_DECLARED["contributions"] = (
    *_DECLARED["contributions"],
    *(Contribution(MEASURES_POINT, measure) for measure in figures.MEASURES),
)
_DECLARED["datasets"] = (*_DECLARED.get("datasets", ()), *figures.DATASETS)
# changes of a place that wait for a person
_DECLARED["links"] = (
    LinkRef("dotmac_customers.point_lookup_link:module", ("customers", "integration")),
)
_DECLARED["contributions"] = (
    *_DECLARED["contributions"],
    Contribution("integration.capability_contracts", Partner("customers", (_ASKS, {}))),
)
_DECLARED["relations"] = (
    *_DECLARED["relations"],
    RelationSpec(
        key="place_changes",
        label=LocalizedText("customers.place_change.of_customer", "Changes of place"),
        of="customer",
        list_code="customers.place_change",
        filter="account_id",
    ),
)
_DECLARED["settings_pages"] += (
    SettingsPageSpec(
        code="customers.places",
        title=LocalizedText("customers.places", "Changes of a customer's place"),
        group="customers",
        fields=(
            *(
                SettingsField("customers", spec.key, "switch", section="accept")
                for spec in place_changes.WAITS.values()
            ),
            SettingsField(
                "customers", place_changes.FAR_METRES.key, "number", section="accept"
            ),
        ),
        sections=(
            SettingsSection(
                "accept", LocalizedText("customers.places.accept", "Who is accepted")
            ),
        ),
        search=("place", "address", "accept"),
        read="customers.settings.read",
        manage="customers.settings.manage",
    ),
)
_MADE = module_manifest(
    *legal.RESOURCES,
    *portal_people.RESOURCES,
    *retention.RESOURCES,
    *risk.RESOURCES,
    *offline.RESOURCES,
    *pays_for.RESOURCES,
    *place_changes.RESOURCES,
    *name_change.RESOURCES,
    *deletion.RESOURCES,
    **_DECLARED,
)
legal.wire()
pays_for.wire()
name_change.wire()
deletion.wire()
portal_people.wire()
place_changes.wire()
# one staff surface: the legal pages join the module's own
_own, _added = _MADE.web_surfaces
_lists, _records = messaging.offered(_MADE.lists, _MADE.records, LIST_SPEC)
module = replace(
    _MADE,
    lists=_lists,
    records=_records,
    web_surfaces=(
        replace(
            _own,
            routers=(*_own.routers, *_added.routers),
            navigation=(*_own.navigation, *_added.navigation),
            pages=(*_own.pages, *_added.pages),
        ),
    ),
)
retention.wire(module)

__all__ = ["module"]
