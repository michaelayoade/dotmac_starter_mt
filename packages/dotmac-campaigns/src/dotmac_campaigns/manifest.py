"""Tenant-only module declaration for campaign progression."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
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
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import OPENERS_POINT, Opener
from dotmac_template_studio import NOTICE_POINT

from dotmac_campaigns import details as _details  # noqa: F401
from dotmac_campaigns.approval import APPROVAL_POINT
from dotmac_campaigns.audience import AUDIENCE_POINT, RIGHT_SERVICE, AudienceSource
from dotmac_campaigns.connection_held import HOLDS_CONNECTIONS
from dotmac_campaigns.definitions import (
    ACTIONS,
    CAMPAIGN,
    SYSTEM_RIGHT,
    wire,
)
from dotmac_campaigns.marketing import (
    ADVERT,
    MARKETING,
    MEMBER,
    NEWS_SIGNUPS,
    campaign_of,
    campaign_of_advert,
    running_campaigns,
)
from dotmac_campaigns.marketing_advert_names import LINKS
from dotmac_campaigns.marketing_links import LANDING_POINT
from dotmac_campaigns.marketing_models import CHANGE as MARKETING_CHANGE
from dotmac_campaigns.marketing_models import MONEY as MARKETING_MONEY
from dotmac_campaigns.marketing_models import NEWS_CHANGE, NEWS_READ
from dotmac_campaigns.marketing_models import READ as MARKETING_READ
from dotmac_campaigns.marketing_reports import READY_REPORTS
from dotmac_campaigns.marketing_results import (
    ADVERT_POINT,
    MONEY_POINT,
    RESULTS_POINT,
)
from dotmac_campaigns.marketing_start import MARKETING_START, SURFACE
from dotmac_campaigns.marketing_tasks import TASK_POINT
from dotmac_campaigns.measured import OFFERED_DATASETS, OFFERED_MEASURES
from dotmac_campaigns.models import TABLES
from dotmac_campaigns.repeating import REPEATED
from dotmac_campaigns.replies import campaign_of_reply, stop_by_word
from dotmac_campaigns.sending import (
    ADDRESS_MISSING,
    CONNECTION_OFF,
    MESSAGES,
    SERVICE_MESSAGES,
    STOPPED,
)
from dotmac_campaigns.settings import SPECS
from dotmac_campaigns.unsubscribe import router as unsubscribe_router

_TITLE = T("campaigns.settings.title", "Campaigns")

_PARTS = (
    ("mailings", "Mailings", CAMPAIGN),
    ("team", "Team", MEMBER),
    ("adverts", "Adverts", ADVERT),
)

#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "mailing_needs_approval": (("campaigns.campaign.plan",),),
    "evidence_days": (),
    "report_days": (),
    "address_days": (),
    "reply_to": (),
    "reply_counts_days": (),
    "series_messages": (),
    "date_late_days": (),
    "date_daily_limit": (),
    "leap_day": (),
    "fail_after": (),
    "count_by": (),
    "unknown_days": (),
    "news_signup": (),
    "news_asks_a_visitor": (),
    "news_asks_a_day": (),
    "news_keep_days": (),
}

module = module_manifest(
    CAMPAIGN,
    MARKETING,
    MEMBER,
    ADVERT,
    NEWS_SIGNUPS,
    relations=tuple(
        RelationSpec(
            key=key,
            label=T(f"campaigns.relation.{key}", label),
            of="marketing_campaign",
            list_code=part.kind.declared.spec.code,
            filter="marketing_campaign_id",
        )
        for key, label, part in _PARTS
    ),
    record_buttons=tuple(
        RecordButton(
            f"campaign_{key}",
            T(f"campaigns.marketing.add_{key}", label),
            of="marketing_campaign",
            list_code=part.kind.declared.spec.code,
            action="create",
            filter="marketing_campaign_id",
        )
        for key, label, part in (
            ("mailing", "New mailing", CAMPAIGN),
            ("member", "Add to the team", MEMBER),
            ("advert", "Link an advert", ADVERT),
        )
    ),
    datasets=OFFERED_DATASETS,
    code="campaigns",
    version="0.1.0a2",
    core=False,
    dependencies=("party", "template_studio", "durable_timers"),
    short_code="campaigns",
    migration_prefix="ca",
    migration_branch="campaigns",
    tables=TABLES,
    outbox_event_types=(
        "campaigns.recipient_step_due.v1",
        "campaigns.delivery_intent.v1",
        "campaigns.response.v1",
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    audit_actions=(
        *(f"campaigns.campaign.{code}" for code, _ in ACTIONS),
        REPEATED,
    ),
    works_with=(
        "reporting",
        "media_observations",
        "sales",
        "integration",
        "customers",
        "inbox",
    ),
    links=(
        LinkRef("dotmac_campaigns.approval_link:module", ("campaigns", "approvals")),
        LinkRef("dotmac_campaigns.customers_link:module", ("campaigns", "customers")),
        LinkRef(
            "dotmac_campaigns.news_link:module",
            ("campaigns", "forms", "access_link", "template_studio"),
        ),
    ),
    contributions=(
        # a person a news sign-up made is seen through it
        Contribution(
            OPENERS_POINT,
            Opener(
                "campaigns_news_signup",
                "mod_campaigns",
                "campaign_news_signups",
                "new_party_id",
                "outcome",
                ("waiting", "asked", "not_asked", "not_me"),
                NEWS_READ,
                NEWS_CHANGE,
            ),
        ),
        *(Contribution(MEASURES_POINT, measure) for measure in OFFERED_MEASURES),
        Contribution("media_observations.links", Partner("campaigns", LINKS)),
        Contribution("integration.connection_uses", HOLDS_CONNECTIONS),
        # which campaign a lead's advert belongs to
        Contribution("sales.advert_campaign", Partner("campaigns", campaign_of_advert)),
        Contribution("sales.link_campaign", Partner("campaigns", campaign_of)),
        Contribution(
            "sales.running_campaigns", Partner("campaigns", running_campaigns)
        ),
        # which campaign's mailing a writer is replying to
        Contribution("sales.reply_campaign", Partner("campaigns", campaign_of_reply)),
        # "STOP" written back stops marketing to that address
        Contribution("inbox.stop_word", Partner("campaigns", stop_by_word)),
        *(Contribution(REPORTS_POINT, report) for report in READY_REPORTS),
        *(
            Contribution(NOTICE_POINT, message)
            for message in (
                *MESSAGES.values(),
                *SERVICE_MESSAGES.values(),
                STOPPED,
                CONNECTION_OFF,
                ADDRESS_MISSING,
            )
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    STOPPED.code,
                    "The mailing {name} is waiting",
                    "The mailing {name} is waiting: whoever sent it may no longer "
                    "send it. Somebody who may can resume it.",
                    channel,
                ),
            )
            for channel in STOPPED.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    CONNECTION_OFF.code,
                    "The mailing {name} is waiting",
                    "The mailing {name} is waiting: {why}. It goes on when the "
                    "connection is on again and somebody resumes it.",
                    channel,
                ),
            )
            for channel in CONNECTION_OFF.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    ADDRESS_MISSING.code,
                    "The mailing {name} is waiting",
                    "The mailing {name} is waiting: the application's address is not "
                    "set. Once it is, somebody resumes it, with or without what "
                    "waited.",
                    channel,
                ),
            )
            for channel in ADDRESS_MISSING.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(message.code, "{subject}", "{text}", channel),
            )
            for messages in (MESSAGES, SERVICE_MESSAGES)
            for channel, message in messages.items()
        ),
    ),
    extension_points=(
        # who asks and checks an approval; with the setting on and nobody, refused
        ExtensionPoint(
            APPROVAL_POINT,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(
                Ask("ask", when="save", writes=True, shown="nothing"),
                # uses the approval: it is spent in the asker's save
                Ask("clear", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            AUDIENCE_POINT,
            AudienceSource,
            asks=(
                Ask("people", when="save", shown="own_right"),
                Ask("visible", when="save", shown="own_right"),
            ),
            names={"rights": "right"},
        ),
        ExtensionPoint(
            ADVERT_POINT,
            Partner,
            asks=(
                # the adverts' names are said by their giver (`lets_see`)
                Ask("offered", when="save"),
                # sums, and money only to who may see it
                Ask("figures", when="page", shown="asker:campaigns.marketing_campaign"),
            ),
        ),
        # counts, and money only to who may see it
        ExtensionPoint(
            RESULTS_POINT,
            Partner,
            asks=(
                Ask("target", when="page", shown="asker:campaigns.marketing_campaign"),
            ),
        ),
        ExtensionPoint(
            MONEY_POINT,
            Partner,
            asks=(Ask("target", when="page", shown="own_right"),),
        ),
        ExtensionPoint(
            TASK_POINT,
            Partner,
            asks=(
                Ask("make", when="save", writes=True, shown="nothing"),
                Ask("about", when="page", shown="own_right"),
            ),
        ),
        ExtensionPoint(LANDING_POINT, Partner, asks=(Ask("target", when="page"),)),
    ),
    web_surfaces=(SURFACE,),
    column_catalogues=(MARKETING_START.catalogue,),
    permissions=(
        # apart from writing mailings: who writes one must not switch off the
        # approval of their own
        PermissionSpec(
            "campaigns.approval.configure",
            "Say whether mailings wait for approval.",
            default_roles=("admin",),
        ),
        # the role pack: who sells and who leads the service desk see campaigns
        PermissionSpec(
            MARKETING_READ,
            "See campaigns, their teams, adverts and results.",
            default_roles=("admin", "supervisor"),
        ),
        PermissionSpec(
            MARKETING_CHANGE,
            "Set up and steer campaigns.",
            default_roles=("admin",),
            opens=(MARKETING_READ,),
        ),
        # the commercial manager's, once that role exists
        PermissionSpec(
            MARKETING_MONEY,
            "See and set campaign budgets; see spend and money results.",
            default_roles=("admin",),
            opens=(MARKETING_READ,),
        ),
        PermissionSpec(
            "campaigns.marketing_campaign.export",
            "Export campaigns.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "campaigns.marketing_campaign.import",
            "Import campaigns.",
            default_roles=("admin",),
            sensitive=True,
        ),
        # typed by visitors: addresses of people who may never have confirmed
        PermissionSpec(
            NEWS_READ,
            "See who signed up for news.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            NEWS_CHANGE,
            "Send a news sign-up's link and change the people it made.",
            default_roles=("admin",),
            opens=(NEWS_READ,),
        ),
        PermissionSpec(
            RIGHT_SERVICE,
            "Send service messages, which ask no marketing consent.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            SYSTEM_RIGHT,
            "Held by nobody: what sending notes on a campaign.",
            held_by_nobody=True,
        ),
    ),
    open_pages=(
        OpenPage(
            "GET",
            "/campaign-mail",
            "Stop campaign mail by its link",
            per_address=(300, 900),
            uncounted="allow",
        ),
        OpenPage(
            "GET",
            "/campaign-mail/page.js",
            "Stop campaign mail by its link",
            per_address=(300, 900),
            uncounted="allow",
        ),
        OpenPage(
            "POST",
            "/campaign-mail/open",
            "Stop campaign mail by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
            uncounted="allow",
        ),
        OpenPage(
            "POST",
            "/campaign-mail/stop",
            "Stop campaign mail by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
            uncounted="allow",
        ),
    ),
    api_routers=(unsubscribe_router,),
    jobs=(
        JobSpec(
            code="campaigns.send_due",
            handler="dotmac_campaigns.sending:send_job",
            plane="tenant",
            interval_seconds=60,
            max_interval_seconds=300,
            description="Hand due campaign messages to the messages road.",
        ),
        JobSpec(
            code="campaigns.purge_addresses",
            handler="dotmac_campaigns.sending:purge_job",
            plane="tenant",
            interval_seconds=86400,
            description="Empty addresses and texts whose days are over.",
        ),
    ),
    setting_domains=("campaigns",),
    settings_groups=(SettingsGroup("campaigns", _TITLE, order=60),),
    settings_pages=(
        SettingsPageSpec(
            code="campaigns.sending",
            title=_TITLE,
            group="campaigns",
            fields=tuple(
                SettingsField(
                    "campaigns",
                    spec.key,
                    "switch"
                    if spec.key == "news_signup"
                    else "choice"
                    if spec.key == "count_by"
                    else "switch"
                    if spec.key == "mailing_needs_approval"
                    else "text"
                    if spec.key in ("reply_to", "leap_day")
                    else "number",
                    section="news" if spec.key.startswith("news_") else "sending",
                    manage="campaigns.approval.configure"
                    if spec.key == "mailing_needs_approval"
                    else NEWS_CHANGE
                    if spec.key.startswith("news_")
                    else None,
                    checks=_SETTING_CHECKS.get(spec.key),
                )
                for spec in SPECS
            ),
            sections=(
                SettingsSection("sending", T("campaigns.settings.sending", "Sending")),
                SettingsSection("news", T("campaigns.settings.news", "News sign-up")),
            ),
            read="campaigns.campaign.change",
            manage="campaigns.campaign.change",
        ),
    ),
)
wire(module)

__all__ = ["module"]
