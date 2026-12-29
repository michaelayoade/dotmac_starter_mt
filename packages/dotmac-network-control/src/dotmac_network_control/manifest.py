"""Installable manifest for Network Control."""

from collections.abc import Sequence
from typing import Any, Final

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, ModulePlane
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import Locked, Step, actions_of
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from sqlalchemy.orm import object_session

from dotmac_network_control import (
    acts,
    configs,
    desired,
    message_page,
    own_values,
    sending,
    settings,
)
from dotmac_network_control import record_kinds as _record_kinds  # noqa: F401
from dotmac_network_control.capabilities import NETWORK_CAPABILITIES
from dotmac_network_control.definitions import (
    RELATIONS,
    RESOURCES,
    SEND,
    _approve,
    _cancel,
    _cleared,
    _received,
    _stop,
    _uncertain,
    _unsent,
)
from dotmac_network_control.failed import FailedChanges, UnconfirmedPeers
from dotmac_network_control.feeds import DefaultRoutes
from dotmac_network_control.former_link import FormerHolder
from dotmac_network_control.manage_link import Manage
from dotmac_network_control.models import (
    TENANT_TABLES,
    DeviceAccess,
    DeviceChange,
    DeviceRollout,
    LoginMove,
)
from dotmac_network_control.neighbours import Neighbours
from dotmac_network_control.olt_writes import UnsavedTroubles
from dotmac_network_control.readings import Readings
from dotmac_network_control.remote_carrier import RemoteCarrier
from dotmac_network_control.restore_health import AFTER_RESTORE
from dotmac_network_control.signals import SIGNALS, SignalTroubles
from dotmac_network_control.tasks import FOUND_DEVICES, HandOver, carrier

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "login_harm_limit_number": (("network_control.device_change.approve",),),
    "login_harm_limit_percent": (("network_control.device_change.approve",),),
    "signal_read_minutes": (),
    "signal_levels_per_run": (),
    "weak_signal_dbm": (),
    "dark_port_percent": (),
    "dark_port_least": (),
    "acs_silent_minutes": (),
    "read_neighbour_links": (),
    "call_in_connection": (),
    "call_in_server_admits_only_ours": (("network_control.device_access.change",),),
    "device_checks": (),
    "device_checks_per_hour": (("network_control.device_change.change",),),
    "device_check_targets": (("network_control.device_change.change",),),
    "device_check_own_ranges": (("network_control.device_change.change",),),
    "device_home_list_days": (),
    "device_firmware": (),
    "firmware_devices_at_once": (("network_control.device_firmware.send",),),
    "firmware_from_hour": (),
    "firmware_until_hour": (),
    "device_presets": (),
    "preset_devices_at_most": (("network_control.device_preset.send",),),
    "customer_wifi_change": (),
    "customer_lan_change": (),
    "customer_changes_a_day": (),
    "reset_on_release": (),
    "reset_probe_parameter": (),
    "wifi_name_parameters": (),
    "wifi_key_parameters": (),
    "lan_address_parameters": (),
    "lan_mask_parameters": (),
    "lan_pool_start_parameters": (),
    "lan_pool_end_parameters": (),
    "lan_dns_parameters": (),
    "nonpayment_form": (),
    "message_page_list": (),
    "message_page_speed": (),
    "message_page_seen_days": (),
    "message_page_ready_hours": (),
    "login_changes_per_run": (),
    "olt_additions_per_hour": (),
    "olt_save_wait_minutes": (),
    "olt_unsaved_warning_minutes": (),
    "change_failures_told_after_minutes": (),
    "login_stop_after_failures": (("network_control.sending.change",),),
    "clock_skew_minutes": (),
    "former_report_minutes": (),
    "retry_first_minutes": (),
    "retry_longest_minutes": (),
    "login_connection": (),
    "login_end_session_kinds": (),
    "login_restart_session_kinds": (),
    "login_moves_on": (),
    "automatic_repair": (),
    "rollout_batch": (("network_control.device_rollout.change",),),
    "look_valid_minutes": (("network_control.device_change.change",),),
    "vlan_parameters": (),
    "remote_access_parameters": (),
    "configuration_every_hours": (),
    "configuration_keep_count": (),
    "configuration_keep_days": (),
    "change_needs_approval": (("network_control.device_change.approve",),),
}
#: A change of these takes the settings area's own right: a role that saves the
#: page also does the act.
_GUARDED = (
    "login_harm_limit_number",
    "login_harm_limit_percent",
    "look_valid_minutes",
    "preset_devices_at_most",
    "call_in_server_admits_only_ours",
    "change_needs_approval",
    "rollout_batch",
    "firmware_devices_at_once",
    "login_stop_after_failures",
    "device_checks_per_hour",
    "device_check_targets",
    "device_check_own_ranges",
)

_TITLE = LocalizedText("network_control.settings.title", "Device changes")
_GROUP = LocalizedText("network_control.settings.group", "Network")
_SECTION = LocalizedText("network_control.settings.changes", "Changes")
_SENDING = LocalizedText("network_control.settings.sign_in", "Sign-in server")
_SIGNALS = LocalizedText("network_control.settings.signals", "Customer signal")
_FIRMWARE = LocalizedText("network_control.settings.firmware", "Firmware")
_PRESETS = LocalizedText("network_control.settings.presets", "Presets")
_HOME = LocalizedText("network_control.settings.home", "Customer devices")
_CHECKS = LocalizedText("network_control.settings.checks", "Device checks")
_KINDS = {
    "boolean": "switch",
    "integer": "number",
    "string": "text",
}
_DOMAIN = str(settings.NETWORK_DOMAIN)

_ASKED_FOR: Final = {
    capability: ("network_control", summary, command, observation)
    for capability, (summary, command, observation) in NETWORK_CAPABILITIES.items()
}


module = module_manifest(
    *RESOURCES,
    code="network_control",
    version="0.1.0a1",
    core=False,
    short_code="netctrl",
    migration_prefix="nc",
    migration_branch="network_control",
    tables=TENANT_TABLES,
    relations=RELATIONS,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        APP_KEY_GUARD_V1.name,
    ),
    # the line "The old server is gone" writes itself, for the reason it asks
    audit_actions=("network_control.sending.server_gone",),
    words=(
        *audit_words({"network_control.sending.server_gone": "The old server is gone"}),
        _TITLE,
        _GROUP,
        _SECTION,
        _SENDING,
        _SIGNALS,
        _CHECKS,
        _FIRMWARE,
        _PRESETS,
        _HOME,
    ),
    works_with=(
        "integration",
        "network_inventory",
        "pon_access",
        "network_observability",
        "network_topology",
        "remote_access",
        "network_inventory",
        "network_access",
        "template_studio",
    ),
    links=(
        LinkRef(
            "dotmac_network_control.sending_link:module",
            ("network_control", "integration"),
        ),
    ),
    # who may hold a send back, and what is kept when a device changes hands
    extension_points=(
        # the no is in fixed words
        ExtensionPoint(
            desired.MAY_SEND,
            Check,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ask", when="save", shown="nothing"),),
        ),
        ExtensionPoint(desired.SERVICE_ACCOUNT, Partner),
        ExtensionPoint(
            desired.LOGIN_SECRET,
            Partner,
            asks=(Ask("target", when="job", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(sending.CHARGING_ON, Partner),
        ExtensionPoint(sending.DECIDE_AGAIN, Partner),
        ExtensionPoint(sending.STILL_WANTED, Partner),
        ExtensionPoint(desired.RUNNING_SESSIONS, Partner),
        ExtensionPoint(
            acts.HOLDER_NAME,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save"),),
        ),
        # the answer goes the other way: nothing is given to be shown
        ExtensionPoint(
            FOUND_DEVICES,
            Partner,
            asks=(Ask("found", when="job", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            message_page.LOGIN_SCOPES, Partner, single=True, absent=Absence.LEFT_OUT
        ),
        ExtensionPoint(
            message_page.SIGN_IN_SERVERS,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
        ),
        ExtensionPoint(SIGNALS, Partner),
    ),
    permissions=(
        PermissionSpec(
            code=acts.WIFI,
            description="Change a customer's Wi-Fi name.",
            default_roles=("admin",),
            opens=("network_control.device_access.read",),
        ),
        PermissionSpec(
            code="network_control.sending.read",
            description="See what is sent to each server and device.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="network_control.message_page_rule.read",
            description="See who is shown the message page and why.",
            default_roles=("admin",),
        ),
        # turning sending on can cut customers off
        PermissionSpec(
            code=SEND,
            description="Turn sending to equipment on, and take logins over.",
            default_roles=(SEND,),
            sensitive=True,
        ),
        # held by nobody: given to a person or a role by name, or not at all
        PermissionSpec(
            code=configs.DOWNLOAD,
            description="Download a configuration, its passwords and keys blanked.",
            default_roles=(configs.DOWNLOAD,),
            sensitive=True,
        ),
        PermissionSpec(
            code=configs.ORIGINAL,
            description="Download a configuration with its passwords and keys.",
            held_by_nobody=True,
        ),
        # changes many customers' devices at once
        PermissionSpec(
            code=acts.PRESET_SEND,
            description="Give preset values to many customer devices.",
            held_by_nobody=True,
        ),
        # a wrong image can leave a device dead: held by nobody
        PermissionSpec(
            code=acts.FIRMWARE,
            description="Load firmware onto customer devices.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            code=acts.HOMES,
            description="See the devices in a customer's home.",
            default_roles=(acts.HOMES,),
            sensitive=True,
        ),
    ),
    contributions=(
        Contribution(NOTICE_DECLARATIONS_POINT, own_values.DECLARATION),
        Contribution(MESSAGE_TEXTS_POINT, own_values.TEXT),
        Contribution(
            "integration.capability_contracts",
            Partner("network_control", (_ASKED_FOR, {})),
        ),
        Contribution(
            "network_inventory.device_manage", Partner("network_control", Manage())
        ),
        Contribution("pon_access.hand_over", Partner("network_control", HandOver())),
        Contribution(
            "network_access.end_sessions",
            Partner("network_control", FormerHolder()),
        ),
        Contribution(
            "pon_access.device_actions", Partner("network_control", HandOver())
        ),
        Contribution(
            "remote_access.carrier", Partner("network_control", RemoteCarrier())
        ),
        Contribution(
            "network_observability.troubles",
            Partner("network_control", SignalTroubles()),
        ),
        Contribution(
            "network_observability.troubles",
            Partner("network_control_unsaved", UnsavedTroubles()),
        ),
        Contribution(
            "network_observability.troubles",
            Partner("network_control_failed", FailedChanges()),
        ),
        Contribution(
            "network_observability.troubles",
            Partner("network_control_peers", UnconfirmedPeers()),
        ),
        Contribution(
            "network_observability.reader",
            Partner("network_control", Readings(carrier)),
        ),
        Contribution(
            "network_topology.feeds",
            Partner("network_control", DefaultRoutes(carrier)),
        ),
        Contribution(
            "network_topology.neighbours",
            Partner("network_control", Neighbours(carrier)),
            lets_see=LetsSee(
                ("network_control.device_access.device_ref",),
                "Topology keeps it as an end of a link the device reports.",
                kept=True,
            ),
        ),
    ),
    setting_domains=(_DOMAIN,),
    settings_groups=(SettingsGroup("network", _GROUP, order=70),),
    settings_pages=(
        SettingsPageSpec(
            code="network_control.changes",
            title=_TITLE,
            group="network",
            fields=tuple(
                SettingsField(
                    _DOMAIN,
                    spec.key,
                    "choice" if spec.choices else _KINDS[spec.value_type.value],
                    section=next(
                        (
                            name
                            for name, held in (
                                ("sending", settings.SENDING_SPECS),
                                ("signals", settings.SIGNAL_SPECS),
                                ("checks", settings.CHECK_SPECS),
                                ("firmware", settings.FIRMWARE_SPECS),
                                ("presets", settings.PRESET_SPECS),
                                ("home", settings.HOME_SPECS),
                            )
                            if spec in held
                        ),
                        "changes",
                    ),
                    guards=spec.key in _GUARDED,
                    checks=_SETTING_CHECKS.get(spec.key),
                )
                for spec in settings.SPECS
            ),
            sections=(
                SettingsSection("changes", _SECTION),
                SettingsSection("sending", _SENDING),
                SettingsSection("signals", _SIGNALS),
                SettingsSection("checks", _CHECKS),
                SettingsSection("firmware", _FIRMWARE),
                SettingsSection("presets", _PRESETS),
                SettingsSection("home", _HOME),
            ),
            read="network_control.device_change.read",
            manage="network_control.device_change.approve",
        ),
    ),
    health_sections=(AFTER_RESTORE,),
    jobs=(
        JobSpec(
            code="find_new_devices",
            handler="dotmac_network_control.tasks:find_new_devices",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=900,
            hard_limit_seconds=300,
            description="Ask each OLT for ONTs it has not registered.",
        ),
        JobSpec(
            code="read_call_ins",
            handler="dotmac_network_control.call_ins:read_call_ins",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=900,
            hard_limit_seconds=300,
            description="List devices new to the management server, when set to.",
        ),
        JobSpec(
            code="take_configurations",
            handler="dotmac_network_control.tasks:take_configurations",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            hard_limit_seconds=300,
            description="Keep a changed router or OLT configuration.",
        ),
        JobSpec(
            code="read_signals",
            handler="dotmac_network_control.signals:read_signals",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=300,
            hard_limit_seconds=300,
            description="Read customer signal on each OLT, when set to.",
        ),
        JobSpec(
            code="device_run",
            handler="dotmac_network_control.tasks:device_run",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            hard_limit_seconds=300,
            description="Look at devices and carry approved changes out.",
            # with the module off it only shuts access from outside
            even_off=True,
        ),
    ),
)

actions_of(
    DeviceAccess,
    module=module,
    steps={
        "received": Step(rule=_received),
        "cleared": Step(writes=(DeviceChange,), also=_uncertain, rule=_cleared),
    },
)


def _another_move(locked: Locked, record: Any) -> str | None:
    db = object_session(record)
    assert db is not None
    other = desired.running_move(db, record.tenant_id)
    if other is None or other.id == record.id:
        return None
    return "Another move of logins is under way"


def _go_again(locked: Locked, record: Any, value: Any, now: Any) -> Sequence[Any]:
    record.ended_at = None
    return ()


actions_of(
    LoginMove,
    module=module,
    steps={
        "stop_move": Step(),
        "resume_move": Step(blocked=_another_move, rule=_go_again),
        "stop_return": Step(),
        "resume_return": Step(blocked=_another_move, rule=_go_again),
        "turn_back": Step(blocked=_another_move, rule=_go_again),
        "finish_move": Step(),
        "finish_turn": Step(),
    },
)
actions_of(
    DeviceChange,
    module=module,
    steps={"approve": Step(rule=_approve), "cancel": Step(rule=_cancel)},
)
actions_of(
    DeviceRollout,
    module=module,
    steps={"stop": Step(writes=(DeviceChange,), also=_unsent, rule=_stop)},
)

__all__ = ["module"]
