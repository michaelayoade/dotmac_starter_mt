"""Installable manifest for Network Assurance."""

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_template_studio import NOTICE_POINT

from dotmac_network_assurance.commands import FOLLOW_UP
from dotmac_network_assurance.connection_facts import facts as work_facts
from dotmac_network_assurance.definitions import (
    ASK_VISIT,
    RESOURCES,
    VISIT_ASKED,
    VISITS_THROUGH,
)
from dotmac_network_assurance.from_alarm import PLACE_OF, FromAlarm
from dotmac_network_assurance.models import TENANT_TABLES
from dotmac_network_assurance.notices import OUTAGE, SOLVED, TEXTS
from dotmac_network_assurance.outages import (
    ALARMS,
    BEHIND,
    LINKS,
    NAMES_OF,
    WHO_IS_HIT,
)
from dotmac_network_assurance.settings import (
    DOMAIN,
    EARLIER_TICKET_HOURS,
    PROPOSAL_LAPSE_HOURS,
)

_TITLE = LocalizedText("network_assurance.settings.title", "Outages")
_GROUP = LocalizedText("network_assurance.settings.group", "Outages")
_SECTION = LocalizedText("network_assurance.settings.alarms", "From alarms")

module = module_manifest(
    *RESOURCES,
    code="network_assurance",
    version="0.1.0a2",
    core=False,
    dependencies=("template_studio",),
    links=(
        LinkRef(
            "dotmac_network_assurance.ticket_link:module",
            ("network_assurance", "ticketing"),
        ),
        LinkRef(
            "dotmac_network_assurance.visit_link:module",
            ("network_assurance", "work_orders"),
        ),
        LinkRef(
            "dotmac_network_assurance.ticket_visits:module",
            ("network_assurance", "ticketing", "work_orders"),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            FOLLOW_UP,
            Partner,
            asks=(
                Ask("choices", when="save", shown="asker:network_assurance.incident"),
                Ask("open", when="save", writes=True, shown="nothing"),
                Ask("earlier", when="page", shown="own_right"),
                Ask("link_earlier", when="save", writes=True, shown="nothing"),
                Ask("over", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            WHO_IS_HIT,
            Partner,
            asks=(
                Ask(
                    "hit",
                    when="save",
                    writes=True,
                    shown="asker:network_assurance.incident",
                ),
                Ask(
                    "over",
                    when="save",
                    writes=True,
                    shown="asker:network_assurance.incident",
                ),
                Ask("people", when="save", shown="nothing"),
                Ask("would_hit", when="page", shown="asker:network_assurance.incident"),
            ),
        ),
        ExtensionPoint(BEHIND, Partner),
        # what feeds what, asked by the job; what is next to it, also when an
        # outage is read or published; an outage's reader sees what comes of it
        ExtensionPoint(
            LINKS,
            Partner,
            asks=(
                Ask(
                    "fed_only_by",
                    when="job",
                    shown="asker:network_assurance.incident",
                ),
                Ask("next_to", when="save", shown="asker:network_assurance.incident"),
            ),
        ),
        ExtensionPoint(ALARMS, Partner),
        ExtensionPoint(
            PLACE_OF,
            Partner,
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(NAMES_OF, Partner),
        ExtensionPoint(
            VISITS_THROUGH,
            Partner,
            asks=(Ask("count", when="page", shown="own_right"),),
        ),
    ),
    contributions=(
        Contribution(
            "services.connection_facts",
            Partner("network_assurance", work_facts),
            lets_see=LetsSee(
                (
                    "network_assurance.maintenance_window.summary",
                    "network_assurance.maintenance_window.ends_at",
                ),
                "Who checks a service's connection reads the planned work over it.",
            ),
        ),
        Contribution(NOTICE_POINT, OUTAGE),
        Contribution(NOTICE_POINT, SOLVED),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
        Contribution(
            "network_observability.outage_from",
            Partner("network_assurance", FromAlarm()),
        ),
    ),
    works_with=(
        "services",
        "network_observability",
    ),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("network_outages", _GROUP, order=72),),
    settings_pages=(
        SettingsPageSpec(
            code="network_assurance.outages",
            title=_TITLE,
            group="network_outages",
            fields=(
                SettingsField(
                    str(DOMAIN),
                    PROPOSAL_LAPSE_HOURS.key,
                    "number",
                    section="alarms",
                ),
                SettingsField(
                    str(DOMAIN),
                    EARLIER_TICKET_HOURS.key,
                    "number",
                    section="alarms",
                ),
            ),
            sections=(SettingsSection("alarms", _SECTION),),
            read="network_assurance.incident.read",
            manage="network_assurance.incident.change",
        ),
    ),
    words=(
        _TITLE,
        _GROUP,
        _SECTION,
        *audit_words({VISIT_ASKED: "Asked for a visit"}),
    ),
    audit_actions=(VISIT_ASKED,),
    permissions=(
        PermissionSpec(
            code=ASK_VISIT,
            description="Ask for a visit from an outage (a draft, planned by others).",
            default_roles=("admin",),
            level="do",
        ),
    ),
    short_code="netassure",
    migration_prefix="na",
    migration_branch="network_assurance",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    jobs=(
        JobSpec(
            code="name_who_is_hit",
            handler="dotmac_network_assurance.outages:name_who_is_hit",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            description="Name the services an open outage touches.",
        ),
    ),
)
__all__ = ["module"]
