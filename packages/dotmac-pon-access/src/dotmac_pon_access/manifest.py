"""Installable manifest for PON Access."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_pon_access.connection_facts import facts as pon_facts
from dotmac_pon_access.definitions import HAND_OUT, RELATIONS, RESOURCES
from dotmac_pon_access.feeds import OltFeeds
from dotmac_pon_access.fibre_end import FIBRE_ENDS
from dotmac_pon_access.found import FoundDevices
from dotmac_pon_access.grounds import NOT_COMING_BACK
from dotmac_pon_access.jobs import ENDED_SERVICES_POINT
from dotmac_pon_access.models import TENANT_TABLES
from dotmac_pon_access.service import (
    DEVICE_ACTIONS_POINT,
    DEVICE_CHARGE,
    DEVICE_STOCK,
    GIVEN_EVENT,
    HAND_OUT_CHECK,
    HAND_OVER_POINT,
    SWAPPED_EVENT,
    TAKEN_OFF_EVENT,
    may_send,
)
from dotmac_pon_access.signals import History, Signals, behind
from dotmac_pon_access.visits import POINT as VISITS_POINT

module = module_manifest(
    *RESOURCES,
    code="pon_access",
    signals=("pon_access.device_received",),
    version="0.1.0a1",
    core=False,
    short_code="pon",
    migration_prefix="pn",
    migration_branch="pon_access",
    tables=TENANT_TABLES,
    # what lets "Not coming back" close the device's serial number in stock
    command_grounds=(NOT_COMING_BACK,),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    works_with=(
        "network_assurance",
        "network_observability",
        "network_control",
        "network_topology",
        "work_orders",
        "sales",
        "services",
    ),
    outbox_event_types=(GIVEN_EVENT, SWAPPED_EVENT, TAKEN_OFF_EVENT),
    event_handlers=(
        EventHandlerSpec(
            event_type="services.service.status.v1",
            name="pon_access.service_ended",
            handler="dotmac_pon_access.events:service_status",
            after_absence="catch_up_ended_services",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.done.v1",
            name="pon_access.devices_of_done_visit",
            handler="dotmac_pon_access.visits:visit_done",
            after_absence="nothing",
        ),
    ),
    jobs=(
        JobSpec(
            code="catch_up_ended_services",
            handler="dotmac_pon_access.jobs:catch_up_ended_services",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            mode="own_session",
            description="Mark devices of ended services that were not heard of.",
        ),
    ),
    relations=RELATIONS,
    permissions=(
        PermissionSpec(
            code=HAND_OUT,
            description="Take customer devices back and correct who has them.",
            default_roles=("admin",),
            opens=("pon_access.customer_device.read",),
        ),
        PermissionSpec(
            code="pon_access.customer_device.charge",
            description="Charge for a device that stayed away, and take it back.",
            default_roles=("admin",),
            opens=("pon_access.customer_device.read",),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            HAND_OVER_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("release", when="save", writes=True),
                Ask("receive", when="save", writes=True),
                Ask("correct", when="save", writes=True),
                Ask("hand_to", when="save", writes=True),
                Ask("custody", when="page"),
                Ask("holder", when="save"),
            ),
        ),
        ExtensionPoint(
            DEVICE_ACTIONS_POINT,
            Partner,
        ),
        ExtensionPoint(
            HAND_OUT_CHECK,
            Check,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ask", when="save"),),
        ),
        ExtensionPoint(
            DEVICE_STOCK, Partner, asks=(Ask("take_back", when="save", writes=True),)
        ),
        ExtensionPoint(
            DEVICE_CHARGE,
            Partner,
            asks=(
                Ask("price", when="save", shown="asker:pon_access.customer_device"),
                Ask("stands", when="save", writes="locks", shown="nothing"),
                Ask(
                    "raise_charge",
                    when="save",
                    writes=True,
                    shown="asker:pon_access.customer_device",
                ),
                Ask("take_back", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            VISITS_POINT,
            Partner,
            asks=(
                Ask("serials", when="save"),
                Ask("visit_of", when="save"),
                Ask("service_of", when="save"),
            ),
        ),
        # only reads: a service ended while services are off has ended
        ExtensionPoint(
            ENDED_SERVICES_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("ended", when="job", shown="nothing"),
                # the preview of "Give to a service": offered to who reads services
                Ask("facts", when="save", shown="asker:services.service"),
            ),
        ),
        ExtensionPoint(
            FIBRE_ENDS,
            Partner,
            asks=(
                Ask("choices", when="save"),
                Ask("end_of", when="save"),
                Ask("named", when="save"),
            ),
        ),
    ),
    contributions=(
        Contribution("services.connection_facts", Partner("pon_access", pon_facts)),
        Contribution("network_control.may_send", Check("pon_access", may_send)),
        Contribution(
            "network_control.found_devices", Partner("pon_access", FoundDevices())
        ),
        Contribution("network_topology.feeds", Partner("pon_access", OltFeeds())),
        Contribution("network_control.signals", Partner("pon_access", Signals())),
        Contribution("network_assurance.behind", Partner("pon_access", behind)),
        Contribution("network_observability.series", Partner("pon_access", History())),
    ),
)

__all__ = ["module"]
