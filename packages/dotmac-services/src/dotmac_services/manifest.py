"""Tenant-only manifest for the services owner."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.public_probes import ReadinessCheck
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_services import ports
from dotmac_services.acceptance import BEFORE_ACCEPTANCE_POINT
from dotmac_services.changes import ForChanges
from dotmac_services.connection import CONNECTION_POINT
from dotmac_services.counted import counted_services
from dotmac_services.definitions import ACCEPT, CONTROL, OVERRIDE
from dotmac_services.ended import EndedServices
from dotmac_services.figures import ACTIVATIONS, MEASURES
from dotmac_services.holders import Holders
from dotmac_services.models import TENANT_TABLES
from dotmac_services.offline import OFFLINE, SESSIONS_POINT
from dotmac_services.outages import HERE_NOW, ON_OUTAGE, SAID, ForOutages
from dotmac_services.pages import RESOURCES
from dotmac_services.past import states_on
from dotmac_services.ports import installed_plans_bound
from dotmac_services.risk import PAUSED
from dotmac_services.running import STATUS_EVENT, login_changed
from dotmac_services.standing import DEVICES_OUT, RUNNING
from dotmac_services.stop_told_answer import TOLD

_SETTINGS = "services.settings.manage"
_TITLE = LocalizedText("services.settings.title", "Services")
_SECTION = LocalizedText("services.settings.running", "Running services")
_DEVICES = LocalizedText("services.settings.devices", "Devices at the end")

module = module_manifest(
    *RESOURCES,
    code="services",
    signals=(
        "services.created",
        "services.device_overdue",
        "services.former_connection",
        "services.login_ended",
        "services.login_handed_over",
        "services.logins_older",
        "services.status_changed",
    ),
    version="0.1.0a2",
    core=False,
    dependencies=("customers",),
    works_with=(
        "integration",
        "subscriptions",
        "ticketing",
        "network_access",
        "reporting",
        "pon_access",
        "usage",
        # asks whether a customer was told before a stop for an unpaid period
        "money_flows",
    ),
    datasets=(ACTIVATIONS,),
    extension_points=(
        ExtensionPoint(
            ports.SUBSCRIPTIONS_POINT,
            Partner,
            asks=(
                Ask("facts", when="save"),
                Ask("hold", when="save"),
                Ask("on_account", when="save"),
                Ask("end", when="save", writes=True),
                Ask("without_service", when="job"),
                Ask("running_already", when="save"),
            ),
        ),
        ExtensionPoint(ports.RENEWAL_POINT, Partner),
        ExtensionPoint(
            ports.LOGINS_POINT,
            Partner,
            asks=(
                Ask("made", when="save", writes=True, shown="nothing"),
                Ask("ended", when="save", writes=True, shown="nothing"),
                Ask("handed_over", when="save", writes=True, shown="nothing"),
                Ask("end_sessions", when="save", writes=True, shown="nothing"),
                Ask("lacking", when="save", shown="nothing"),
            ),
        ),
        ExtensionPoint(
            ports.HAND_OVER_POINT,
            Partner,
            asks=(
                Ask("preview", when="page"),
                Ask("told", when="save"),
                Ask("carry", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            ports.ACCOUNT_STOP_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("standing", when="save", writes="locks"),
                Ask("ended", when="job"),
            ),
        ),
        ExtensionPoint(
            ports.EXPECTED_POINT,
            Partner,
            asks=(Ask("target", when="page", shown="asker:services.service"),),
        ),
        ExtensionPoint(
            ports.WAITED_POINT,
            Partner,
            asks=(Ask("target", when="page", shown="asker:services.activations"),),
        ),
        # both asked by "Installation finished": shown first, then checked
        ExtensionPoint(
            ports.EXPECTED_WORK_POINT, Partner, asks=(Ask("waiting", when="save"),)
        ),
        ExtensionPoint(
            ports.START_SAYS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:services.service"),),
        ),
        ExtensionPoint(
            SESSIONS_POINT,
            Partner,
            asks=(Ask("offline_since", when="job", shown="asker:customers.offline"),),
        ),
        ExtensionPoint(
            BEFORE_ACCEPTANCE_POINT,
            Partner,
            # under the right that reads the service
            asks=(Ask("lines", when="page", shown="asker:services.service"),),
        ),
        ExtensionPoint(
            CONNECTION_POINT,
            Partner,
            # who sees: unsaid; other modules' lines on the service's page
            asks=(Ask("target", when="page"),),
        ),
        ExtensionPoint(
            ports.LINE_SERVICE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # also asked when an event is delivered, outside a job
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.START_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="job", writes=True, shown="nothing"),),
        ),
        # only reads: what was done while visits are off is still done
        ExtensionPoint(
            ports.INSTALLATIONS_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ready", when="job", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.ACCOUNT_HOLDS_POINT,
            Partner,
            # a list kept by collections that is off is not acted on: nobody
            # there would lift the hold once it is paid
            absent=Absence.LEFT_OUT,
            # only the job reads it, to stop or start services
            asks=(Ask("standing", when="job", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.PROJECT_INSTALLATIONS_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ready", when="job", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.COLLECTED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.DEVICE_OFF_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ports.LEFT_BEHIND_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ports.FETCHED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            ports.COLLECT_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ports.UNCOLLECT_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            ports.NETWORK_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("want", when="save", writes=True, shown="asker:services.service"),
                Ask("hold", when="save", writes=True, shown="asker:services.service"),
                Ask("stopped", when="save", shown="nothing"),
                Ask("session_by_hand", when="save", shown="nothing"),
                Ask("seen_off_since", when="save", shown="nothing"),
                Ask("follow", when="job", writes=True, shown="asker:services.service"),
            ),
        ),
        ExtensionPoint(
            ports.SPEEDS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("plan", when="save", shown="asker:services.service"),
                Ask("committed", when="save", shown="nothing"),
            ),
        ),
        ExtensionPoint(
            ports.ADDRESSES_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("ranges", when="page"),
                Ask("give", when="save", writes=True, refusals=(ports.AddressRefused,)),
                Ask("prefix_ranges", when="page"),
                Ask(
                    "give_prefix",
                    when="save",
                    writes=True,
                    refusals=(ports.AddressRefused,),
                ),
                Ask("release", when="save", writes=True),
                Ask("sites", when="page"),
                Ask("after_move", when="save"),
                Ask("relocate", when="save", writes=True),
                Ask("hold", when="save", writes=True),
                Ask("held_by", when="page"),
                Ask("free", when="save", writes=True),
                Ask("free_left", when="job", writes=True),
                Ask("routes_of", when="save"),
                Ask("of_service", when="page"),
                Ask("site_name", when="save"),
            ),
        ),
        ExtensionPoint(
            ports.SITE_NAMES_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(
            ports.HOLD_UNTIL_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
    ),
    links=(
        LinkRef(
            "dotmac_services.ipam_customer_search_link:module",
            ("ipam", "services", "customers"),
        ),
        LinkRef(
            "dotmac_services.network_access_customer_search_link:module",
            ("network_access", "services", "customers"),
        ),
        LinkRef(
            "dotmac_services.pon_access_customer_search_link:module",
            ("pon_access", "services", "customers"),
        ),
        LinkRef(
            "dotmac_services.customer_search_link:module", ("services", "customers")
        ),
        LinkRef(
            "dotmac_services.sales_link:module",
            ("services", "sales", "subscriptions"),
        ),
        LinkRef(
            "dotmac_services.visit_link:module",
            ("services", "sales", "subscriptions", "work_orders"),
        ),
        LinkRef("dotmac_services.installed_link:module", ("services", "subscriptions")),
        # a service loaded as running has its record before charging starts
        LinkRef(
            "dotmac_services.loaded_link:module",
            ("services", "subscriptions", "money_flows"),
        ),
        # beside the switch: services a stop would change the record of only
        LinkRef(
            "dotmac_services.unlinked_link:module",
            ("services", "subscriptions", "network_access", "money_flows"),
        ),
        LinkRef(
            "dotmac_services.acceptance_visit_link:module",
            ("services", "work_orders"),
        ),
        LinkRef(
            "dotmac_services.acceptance_project_link:module",
            ("services", "sales", "subscriptions", "projects"),
        ),
        LinkRef(
            "dotmac_services.acceptance_bill_link:module",
            ("services", "subscriptions"),
        ),
        LinkRef("dotmac_services.take_over_link:module", ("services", "subscriptions")),
        LinkRef("dotmac_services.place_link:module", ("services", "customers")),
        LinkRef("dotmac_services.customer_events:module", ("services", "customers")),
        LinkRef("dotmac_services.collection_link:module", ("services", "work_orders")),
        LinkRef("dotmac_services.addresses_link:module", ("services", "ipam")),
        LinkRef(
            "dotmac_services.network_link:module",
            ("services", "network_access", "network_control"),
        ),
        LinkRef(
            "dotmac_services.network_alarms_link:module",
            ("services", "network_access", "network_control", "network_observability"),
        ),
        LinkRef("dotmac_services.speed_link:module", ("services", "subscriptions")),
        LinkRef("dotmac_services.device_link:module", ("services", "pon_access")),
        LinkRef(
            "dotmac_services.use_link:module", ("services", "usage", "usage_rating")
        ),
        LinkRef(
            "dotmac_services.payers_link:module",
            ("services", "subscriptions", "billing", "usage_rating"),
        ),
        LinkRef(
            "dotmac_services.sessions_link:module",
            ("services", "network_access", "usage"),
        ),
        LinkRef("dotmac_services.sites_link:module", ("services", "network_inventory")),
        LinkRef(
            "dotmac_services.move_hold_link:module", ("services", "service_changes")
        ),
    ),
    contributions=(
        *(Contribution(MEASURES_POINT, measure) for measure in MEASURES),
        # for who missed that one ended
        Contribution("pon_access.ended_services", Partner("services", EndedServices())),
        Contribution("customers.risk_facts", Partner("services.paused", PAUSED)),
        Contribution(
            "customers.offline_services", Partner("services.offline", OFFLINE)
        ),
        # where logins are composed, a changed one is told to the network
        Contribution(
            "network_access.login_changed", Partner("services", login_changed)
        ),
        Contribution("customers.still_stands", Partner("services.running", RUNNING)),
        Contribution("usage.counted_services", Partner("services", counted_services)),
        Contribution("subscriptions.service_states", Partner("services", states_on)),
        Contribution("money_flows.stop_told", Partner("services", TOLD)),
        Contribution(
            "ticketing.outages_now",
            Partner("services.outages", SAID),
            lets_see=LetsSee(
                (
                    "services.service_outage.started_at",
                    "services.service_outage.said",
                ),
                "A customer about to report a fault reads those already known.",
            ),
        ),
        Contribution(
            "customers.still_stands", Partner("services.devices_out", DEVICES_OUT)
        ),
        # what may be told to an outside address: its name and status only
        Contribution(
            "integration.told_outside",
            Partner("services", {"service": {"number": "label", "status": "status"}}),
        ),
    ),
    short_code="services",
    migration_prefix="se",
    migration_branch="services",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    setting_domains=("services",),
    words=(_TITLE, _SECTION, _DEVICES),
    settings_groups=(SettingsGroup("services", _TITLE, order=61),),
    settings_pages=(
        SettingsPageSpec(
            code="services.running",
            title=_TITLE,
            group="services",
            fields=(
                SettingsField(
                    "services", "offline.quiet_minutes", "number", section="running"
                ),
                SettingsField(
                    "services",
                    "subscription.start_on_install_plan_codes",
                    "text",
                    section="running",
                ),
                SettingsField("services", "end.device", "text", section="devices"),
                SettingsField(
                    "services", "end.device_days", "number", section="devices"
                ),
                SettingsField(
                    "services", "end.device_charged", "switch", section="devices"
                ),
                SettingsField(
                    "services", "end.device_charge", "text", section="devices"
                ),
                SettingsField(
                    "services", "end.device_charge_currency", "text", section="devices"
                ),
                SettingsField(
                    "services", "end.device_charge_tax", "text", section="devices"
                ),
                SettingsField(
                    "services",
                    "end.device_charge_includes_tax",
                    "switch",
                    section="devices",
                ),
                SettingsField(
                    "services",
                    "end.collect_again_days",
                    "number",
                    section="running",
                ),
                SettingsField(
                    "services", "move.old_range_days", "number", section="running"
                ),
                SettingsField("services", "end.visit_text", "text", section="devices"),
                SettingsField("services", "end.bring_text", "text", section="devices"),
                SettingsField(
                    "services", "override.max_days", "number", section="running"
                ),
                SettingsField(
                    "services", "close_running_services", "choice", section="running"
                ),
                SettingsField(
                    "services", "close_devices_out", "choice", section="running"
                ),
                SettingsField(
                    "services", "network.on_off_values", "text", section="running"
                ),
                SettingsField(
                    "services", "network.vlan_paths", "text", section="running"
                ),
                SettingsField(
                    "services",
                    "network.stop_list_days",
                    "number",
                    section="running",
                ),
                SettingsField(
                    "services", "customer.hold_text", "text", section="running"
                ),
                SettingsField(
                    "services", "customer.login_pending_text", "text", section="running"
                ),
                SettingsField(
                    "services", "customer.outage_text", "text", section="running"
                ),
                SettingsField(
                    "services", "customer.pause_button", "switch", section="running"
                ),
                SettingsField(
                    "services",
                    "acceptance.new_services_wait",
                    "switch",
                    section="running",
                ),
                SettingsField(
                    "services", "connection.show_customer", "switch", section="running"
                ),
            ),
            sections=(
                SettingsSection("running", _SECTION),
                SettingsSection("devices", _DEVICES),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    permissions=(
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of services.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=CONTROL,
            description="Pause, stop, resume and end a service.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=ACCEPT,
            description="Accept a new service, or say what it still needs.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=OVERRIDE,
            description="Keep a stopped service on, with a reason and an end.",
            default_roles=("admin",),
        ),
    ),
    outbox_event_types=(STATUS_EVENT,),
    jobs=(
        JobSpec(
            code="run_services",
            handler="dotmac_services.jobs:run_services",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            permissions=(CONTROL,),
            description="Lift ended causes, follow subscriptions and the network.",
        ),
    ),
)

#: For an application that also composes visits, collections and money flows:
#: what they announce changes a service. The plain module works without them.
module_with_events = replace(
    module,
    dependencies=(*module.dependencies, "work_orders", "collections", "money_flows"),
    works_with=(
        *(name for name in module.works_with if name != "money_flows"),
        "projects",
        "pon_access",
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="catch_up_installations",
            handler="dotmac_services.events:catch_up_installations",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            mode="own_session",
            permissions=(CONTROL,),
            description="Record finished installations that were not heard of.",
        ),
        JobSpec(
            code="catch_up_holds",
            handler="dotmac_services.events:catch_up_holds",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            mode="own_session",
            permissions=(CONTROL,),
            description="Follow holds for non-payment that were not heard of.",
        ),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type="work_orders.installation.ready.v1",
            name="services.installed",
            handler="dotmac_services.events:installation_ready",
            after_absence="catch_up_installations",
        ),
        EventHandlerSpec(
            event_type="projects.installation.ready.v1",
            name="services.project_installed",
            handler="dotmac_services.events:project_installation_ready",
            after_absence="catch_up_installations",
        ),
        *(
            EventHandlerSpec(
                event_type=f"pon_access.customer_device.{what}.v1",
                name=f"services.device_{what}",
                handler=f"dotmac_services.events:device_{what}",
                after_absence="nothing",
            )
            for what in ("given", "swapped", "taken_off")
        ),
        EventHandlerSpec(
            event_type="subscriptions.contract.status.v1",
            name="services.subscription_status",
            handler="dotmac_services.events:subscription_status",
            # the job follows every subscription again on each run
            after_absence="run_services",
        ),
        EventHandlerSpec(
            event_type="collections.subject.access_hold.v1",
            name="services.collections_hold",
            handler="dotmac_services.events:collections_hold",
            after_absence="catch_up_holds",
        ),
        EventHandlerSpec(
            event_type="money_flows.funded_charge.access.v1",
            name="services.prepaid_charge",
            handler="dotmac_services.events:prepaid_charge",
            # the job asks the money of every service again
            after_absence="run_services",
        ),
    ),
)

#: As ``module_with_events``, for an application that composes service changes
#: too: services answers for its services there.
module_with_changes = replace(
    module_with_events,
    dependencies=(*module_with_events.dependencies, "service_changes"),
    contributions=(
        *module_with_events.contributions,
        Contribution(
            "service_changes.services", Partner("services_for_changes", ForChanges())
        ),
    ),
)

#: As ``module_with_changes``, with what services says to network assurance
#: (who an outage hits) and to addresses (who can hold one). Each is chosen on
#: its own: with either absent, its part is simply not asked.
module_with_network = replace(
    module_with_changes,
    works_with=(*module_with_changes.works_with, "network_assurance", "ipam"),
    contributions=(
        *module_with_changes.contributions,
        Contribution(
            "network_assurance.who_is_hit", Partner("services_hit", ForOutages())
        ),
        Contribution("ipam.holders", Partner("services_holders", Holders())),
    ),
    relations=(*module_with_changes.relations, ON_OUTAGE, *HERE_NOW),
    # an address given from the address pages shows on the service at once
    event_handlers=(
        *module_with_changes.event_handlers,
        *(
            EventHandlerSpec(
                event_type=f"ipam.{what}.v1",
                name=f"services.addresses.{what.replace('.', '_')}",
                handler="dotmac_services.events:addresses_changed",
                # the run reads the addresses of every running service again
                after_absence="run_services",
            )
            for what in (
                "address.assigned",
                "assignment.released",
                "assignment.moved",
                "prefix.delegated",
            )
        ),
    ),
)

#: As ``module_with_network``, for an application that composes subscriptions
#: too: an installed service of a plan that starts when installed is started.
module_with_starting = replace(
    module_with_network,
    dependencies=(*module_with_network.dependencies, "subscriptions"),
    works_with=tuple(
        name for name in module_with_network.works_with if name != "subscriptions"
    ),
    readiness_checks=(
        *module_with_network.readiness_checks,
        ReadinessCheck("services.installed_plans", installed_plans_bound),
    ),
    jobs=(
        *module_with_network.jobs,
        JobSpec(
            code="start_installed",
            handler="dotmac_services.jobs:start_installed",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            permissions=("subscriptions.subscription.activate",),
            description="Start the subscription of an installed service.",
        ),
    ),
)

__all__ = [
    "module",
    "module_with_changes",
    "module_with_events",
    "module_with_network",
    "module_with_starting",
]
