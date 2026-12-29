"""Choices of the service module."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_value,
)
from sqlalchemy.orm import Session

SERVICES_DOMAIN: Final = SettingDomain("services")

OVERRIDE_MAX_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="override.max_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Longest override of a stopped service, days",
    description="An administrator keeps a service on for at most this long.",
    min_value=1,
    max_value=90,
)
NETWORK_SWITCH: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="network.on_off_values",
    value_type=SettingValueType("string"),
    default="",
    label="Device values that switch a service on and off",
    description=("Empty: the network is not told, and the difference is shown."),
)
VLAN_PATHS: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="network.vlan_paths",
    value_type=SettingValueType("string"),
    default="",
    label="Device values that hold the service VLAN",
    description="Comma separated. A service with a VLAN is refused without them.",
)
HOLD_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="customer.hold_text",
    value_type=SettingValueType("string"),
    default="Switched off for now. Please contact us.",
    label="What a customer reads while staff hold their service",
    description="Shown to the customer. The reason staff gave is not shown.",
)
LOGIN_PENDING_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="customer.login_pending_text",
    value_type=SettingValueType("string"),
    default="Your change is on its way.",
    label="What a customer reads until a login change has reached the network",
    description="Shown beside their login.",
)
OUTAGE_WORDS: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="customer.outage_text",
    value_type=SettingValueType("string"),
    default="We know of a fault affecting your service.",
    label="What a customer reads while an outage hits their service",
    description="Shown to the customer. What staff wrote about it is not shown.",
)
PAUSE_BUTTON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="customer.pause_button",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Pause and Resume on the customer's service page",
    description="Who may pause, and for how long, stays as the plan side says.",
)
DEVICE_CHARGED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_charged",
    value_type=SettingValueType("boolean"),
    default=False,
    label="The customer pays for a device of ours that does not come back",
    description="The device is marked for invoicing. Nothing is charged by itself.",
)
DEVICE_CHARGE: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_charge",
    value_type=SettingValueType("string"),
    default="",
    label="Charge for a device that stays away",
    description="Empty: what the item costs the company.",
)
DEVICE_CHARGE_CURRENCY: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_charge_currency",
    value_type=SettingValueType("string"),
    default="",
    label="Currency of that charge",
)
DEVICE_CHARGE_TAX: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_charge_tax",
    value_type=SettingValueType("string"),
    default="",
    label="Tax category of that charge",
)
DEVICE_CHARGE_INCLUDES_TAX: Final[SettingSpec[bool]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_charge_includes_tax",
    value_type=SettingValueType("boolean"),
    default=False,
    label="That charge includes tax",
)
DEVICE_CHOICES: Final = ("visit", "brings", "keep")
END_DEVICE: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device",
    value_type=SettingValueType("string"),
    default="visit",
    label="Fetching the device when a service ends (visit, brings or keep)",
    description="Only for a service with a device recorded. Staff may say otherwise.",
)
END_DEVICE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.device_days",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days after the end when a device still out is followed up",
    description="A reminder and a staff message. Nothing is charged.",
    min_value=1,
    max_value=365,
)
STOP_LIST_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="network.stop_list_days",
    value_type=SettingValueType("integer"),
    default=90,
    label="Days after the end when a service to stop by hand moves to its own tab",
    description="It stays listed until somebody has checked that it is off.",
    min_value=1,
    max_value=3650,
)
END_DEVICE_AGAIN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.collect_again_days",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days until a visit to collect that was let go is drafted again",
    description=(
        "While the device is still out and followed up, which ends 30 days "
        "after the first visit is due. 0: never."
    ),
    min_value=0,
    max_value=30,
)
OLD_RANGE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="move.old_range_days",
    value_type=SettingValueType("integer"),
    default=30,
    label="Days an IPv6 range left at a move is kept before it is free",
    description="Nobody else is given it until then. 0: free at once.",
    min_value=0,
    max_value=365,
)
END_VISIT_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.visit_text",
    value_type=SettingValueType("string"),
    default="We will arrange a visit to fetch our device.",
    label="What an ended customer reads where we fetch the device",
    description="Part of the message that a service has ended.",
)
END_BRING_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="end.bring_text",
    value_type=SettingValueType("string"),
    default="Please bring our device back to us.",
    label="What an ended customer reads where they bring the device",
    description="Part of the message that a service has ended.",
)
START_ON_INSTALL: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="subscription.start_on_install_plan_codes",
    value_type=SettingValueType("string"),
    default="",
    label="Plans that start when installed",
    description=(
        "Plan codes, separated by commas. Others are started by staff. A prepaid "
        "customer's plan starts here only once it is paid."
    ),
)
CLOSE_RUNNING_SERVICES: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="close_running_services",
    value_type=SettingValueType("string"),
    default="block",
    label="Running services when a customer is closed",
    description="nothing, warn, or block: not closed while any stands.",
    allowed={"nothing", "warn", "block"},
)
CLOSE_DEVICES_OUT: Final[SettingSpec[str]] = SettingSpec(
    domain=SERVICES_DOMAIN,
    key="close_devices_out",
    value_type=SettingValueType("string"),
    default="warn",
    label="Devices still out when a customer is closed",
    description="nothing, warn, or block: not closed while any stands.",
    allowed={"nothing", "warn", "block"},
)
_SPECS = (
    CLOSE_RUNNING_SERVICES,
    CLOSE_DEVICES_OUT,
    END_DEVICE,
    END_DEVICE_DAYS,
    STOP_LIST_DAYS,
    END_DEVICE_AGAIN_DAYS,
    OLD_RANGE_DAYS,
    END_VISIT_TEXT,
    END_BRING_TEXT,
    START_ON_INSTALL,
    OVERRIDE_MAX_DAYS,
    NETWORK_SWITCH,
    VLAN_PATHS,
    HOLD_TEXT,
    LOGIN_PENDING_TEXT,
    OUTAGE_WORDS,
    PAUSE_BUTTON,
    DEVICE_CHARGED,
    DEVICE_CHARGE,
    DEVICE_CHARGE_CURRENCY,
    DEVICE_CHARGE_TAX,
    DEVICE_CHARGE_INCLUDES_TAX,
)
register_specs(list(_SPECS))


def start_on_install_codes(db: Session, tenant_id: UUID) -> frozenset[str]:
    """The plans that start when installed, as set here."""
    said = resolve_value(
        db, START_ON_INSTALL.domain, START_ON_INSTALL.key, tenant_id=tenant_id
    )
    return frozenset(c.strip() for c in str(said or "").split(",") if c.strip())


SETTING_KEYS = tuple(spec.key for spec in _SPECS)

__all__ = [
    "HOLD_TEXT",
    "LOGIN_PENDING_TEXT",
    "NETWORK_SWITCH",
    "OVERRIDE_MAX_DAYS",
    "SERVICES_DOMAIN",
    "SETTING_KEYS",
    "START_ON_INSTALL",
    "VLAN_PATHS",
]
