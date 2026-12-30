"""Installable manifest for Service Changes."""

from datetime import datetime
from typing import Any

from dotmac_customers import (
    EVER_HAD_POINT,
    Named,
)
from dotmac_kernel.commands import Locked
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
from dotmac_kernel.modules import LinkRef, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PLACES_V1,
    ROLE_RIGHTS_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import object_session

from dotmac_service_changes.definitions import APPLY, CONFIRM
from dotmac_service_changes.hand_over import HandOver
from dotmac_service_changes.jobs import VISITS_POINT
from dotmac_service_changes.models import TENANT_TABLES, ServiceChangeRequest
from dotmac_service_changes.pages import RESOURCES
from dotmac_service_changes.ports import (
    ADD_ONS_POINT,
    ADDRESSES_POINT,
    COVERAGE_POINT,
    PLANS_SIDE,
    SERVICES_SIDE,
)
from dotmac_service_changes.requests import (
    cancel,
    cancellable,
    confirm,
    confirm_outside,
    confirmable,
    confirmable_outside,
    day_offered,
    hold_first,
    installed_on,
    make_move_visit,
    refuse,
    reprice,
    set_area,
    visit_offered,
)

_SETTINGS = "service_changes.settings.manage"
_TITLE = LocalizedText("service_changes.settings.title", "Plan and address changes")
_SECTION = LocalizedText("service_changes.settings.changes", "Changes")

module = module_manifest(
    *RESOURCES,
    code="service_changes",
    keeps_money=True,
    # Requests pending or approved are counted by their running statuses.
    still_open=(
        OpenWork(
            "service_change_requests",
            "status = 'APPLIED' AND execution_state NOT IN ('COMPLETED', 'FAILED')",
            "changes applied whose work is not finished",
        ),
    ),
    version="0.1.0a2",
    core=False,
    dependencies=("customers",),
    works_with=("work_orders", "services"),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "service_changes.requests",
                Named(
                    "Change requests",
                    ServiceChangeRequest.customer_id,
                ),
            ),
        ),
        # where a service goes to another customer, what was asked is called off
        Contribution(
            "services.hand_over",
            Partner("service_changes", HandOver()),
            lets_see=LetsSee(
                ("service_changes.change_request.label",),
                "Who hands a service over reads which requests are called off.",
            ),
        ),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type="work_orders.installation.ready.v1",
            name="service_changes.visit_done",
            handler="dotmac_service_changes.events:visit_done",
            after_absence="catch_up_visits",
        ),
    ),
    short_code="servicechanges",
    migration_prefix="sch",
    migration_branch="service_changes",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        ROLE_RIGHTS_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        PLACES_V1.name,
    ),
    extension_points=(
        ExtensionPoint(
            SERVICES_SIDE,
            Partner,
            asks=(
                Ask("service_of", when="save"),
                Ask("own_services", when="save"),
                Ask("own_places", when="save"),
                Ask("subscription_of", when="save"),
                Ask("charged_elsewhere", when="save"),
                Ask("held_because", when="save"),
                Ask("is_at", when="save"),
                Ask("hold", when="save", writes=True),
                Ask("free", when="save", writes=True),
                Ask("people", when="save"),
                Ask("label_of", when="save"),
                Ask("connection", when="save"),
                Ask("sites", when="save"),
                Ask("address_after", when="save"),
                Ask("places", when="save"),
                Ask("place_label", when="save"),
                Ask("place_of", when="save"),
                Ask("move", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            PLANS_SIDE,
            Partner,
            asks=(
                Ask("quote", when="save"),
                Ask("limit", when="save"),
                Ask("person", when="save"),
                Ask("offered", when="save"),
                Ask("closed", when="save"),
                Ask("can_change", when="save"),
                Ask("lapsed", when="save"),
                Ask("change", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            ADD_ONS_POINT,
            Partner,
            asks=(
                Ask("offered", when="save"),
                Ask("quote", when="save"),
                Ask("add", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            ADDRESSES_POINT, Partner, asks=(Ask("target", when="save", writes=True),)
        ),
        ExtensionPoint(
            VISITS_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            # by the catch-up job and when the event is heard
            asks=(Ask("done", when="save", shown="nothing"),),
        ),
        ExtensionPoint(COVERAGE_POINT, Partner, asks=(Ask("target", when="save"),)),
    ),
    links=(
        LinkRef(
            "dotmac_service_changes.coverage_link:module",
            ("service_changes", "sales", "customers"),
        ),
    ),
    setting_domains=("service_changes",),
    words=(_TITLE, _SECTION),
    settings_groups=(SettingsGroup("service_changes", _TITLE, order=64),),
    settings_pages=(
        SettingsPageSpec(
            code="service_changes.general",
            title=_TITLE,
            group="service_changes",
            fields=(
                SettingsField(
                    "service_changes",
                    "change.starts",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "move.fee",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "move.fee_currency",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "move.hold_days",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "move.fee_tax_category",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "move.fee_includes_tax",
                    "switch",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "portal.ask_beyond_limit",
                    "switch",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "portal.money_asks_staff",
                    "text",
                    section="changes",
                    checks=(),
                ),
                SettingsField(
                    "service_changes",
                    "portal.add_ons",
                    "switch",
                    section="changes",
                    checks=(),
                ),
            ),
            sections=(SettingsSection("changes", _SECTION),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    permissions=(
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of service changes.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=APPLY,
            description="Carry out an agreed change (done by the job).",
            held_by_nobody=True,
        ),
        PermissionSpec(
            code=CONFIRM,
            description="Agree to a change of plan or a move for a customer.",
            default_roles=("admin",),
        ),
    ),
    jobs=(
        JobSpec(
            code="carry_changes",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_service_changes.jobs:carry_changes",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            description="Carry out agreed changes whose day has come.",
        ),
        JobSpec(
            code="catch_up_visits",
            handler="dotmac_service_changes.jobs:catch_up_visits",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            mode="own_session",
            description="Mark moves whose finished visit was not heard of.",
        ),
    ),
)


def _reprice(locked: Locked, row: Any, value: Act, now: datetime) -> list[Any]:
    session = object_session(row)
    assert session is not None
    reprice(session, row, now)
    return []


def _set_area(locked: Locked, row: Any, value: Act, now: datetime) -> list[Any]:
    session = object_session(row)
    assert session is not None
    set_area(session, row, str(value.values.get("area") or ""), now)
    return []


def _by_itself(locked: Locked, row: Any) -> str:
    return "It is carried out by itself on its day."


actions_of(
    ServiceChangeRequest,
    module=module,
    steps={
        "reprice": Step(rule=_reprice),
        "set_area": Step(rule=_set_area),
        "apply": Step(blocked=_by_itself),
    },
)
carried_by(
    ServiceChangeRequest,
    "confirm",
    confirm,
    why_not=confirmable,
    inside=True,
    moves_value=False,
    audiences=("customer",),
    first=hold_first,
)
carried_by(
    ServiceChangeRequest,
    "confirm_outside",
    confirm_outside,
    why_not=confirmable_outside,
    inside=True,
    moves_value=False,
    first=hold_first,
)

carried_by(ServiceChangeRequest, "refuse", refuse, moves_value=False, inside=True)
carried_by(
    ServiceChangeRequest,
    "cancel",
    cancel,
    why_not=cancellable,
    inside=True,
    moves_value=False,
    audiences=("customer",),
)
carried_by(
    ServiceChangeRequest,
    "make_visit",
    make_move_visit,
    why_not=visit_offered,
    moves_value=False,
)
carried_by(
    ServiceChangeRequest,
    "installed_on",
    installed_on,
    why_not=day_offered,
    moves_value=False,
)

__all__ = ["module"]
