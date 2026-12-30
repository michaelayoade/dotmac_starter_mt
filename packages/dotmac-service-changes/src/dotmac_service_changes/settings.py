"""When an agreed change starts, and what a move costs."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

CHANGES_DOMAIN: Final = SettingDomain("service_changes")
AT_ONCE: Final = "at_once"

STARTS: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="change.starts",
    value_type=SettingValueType("string"),
    default="next_period",
    label="When an agreed change starts (next_period or at_once)",
    description="Anything but at_once means the next period.",
)
MOVE_FEE: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="move.fee",
    value_type=SettingValueType("string"),
    default="",
    label="Fee for moving a service",
    description="Empty: no fee.",
)
MOVE_CURRENCY: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="move.fee_currency",
    value_type=SettingValueType("string"),
    default="",
    label="Currency of the fee for moving",
)
MOVE_TAX: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="move.fee_tax_category",
    value_type=SettingValueType("string"),
    default="",
    label="Tax category of the fee for moving",
)
MOVE_INCLUDES_TAX: Final[SettingSpec[bool]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="move.fee_includes_tax",
    value_type=SettingValueType("boolean"),
    default=False,
    label="The fee for moving includes tax",
)
HOLD_DAYS: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="move.hold_days",
    value_type=SettingValueType("string"),
    default="30",
    label="Days a new address is held for an agreed move",
)
ASK_BEYOND: Final[SettingSpec[bool]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="portal.ask_beyond_limit",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers may ask for a plan beyond the portal's limit",
    description="On: it is sent to staff, who agree or refuse it.",
)
MONEY_ASKS_STAFF: Final[SettingSpec[str]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="portal.money_asks_staff",
    value_type=SettingValueType("string"),
    default="overdue",
    label="Money to pay that sends a plan change to staff (overdue, any or never)",
    description="An agreed price is always decided by staff.",
)
#: The switch of the link with subscriptions (``portal_add_ons``).
ADD_ONS: Final[SettingSpec[bool]] = SettingSpec(
    domain=CHANGES_DOMAIN,
    key="portal.add_ons",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers add add-ons themselves",
    description="Only add-ons ticked for customers, at their published price.",
)
register_specs(
    [
        STARTS,
        MOVE_FEE,
        MOVE_CURRENCY,
        MOVE_TAX,
        MOVE_INCLUDES_TAX,
        HOLD_DAYS,
        ASK_BEYOND,
        MONEY_ASKS_STAFF,
        ADD_ONS,
    ]
)
SETTING_KEYS: Final = (
    STARTS.key,
    MOVE_FEE.key,
    MOVE_CURRENCY.key,
    MOVE_TAX.key,
    MOVE_INCLUDES_TAX.key,
    HOLD_DAYS.key,
    ASK_BEYOND.key,
    MONEY_ASKS_STAFF.key,
    ADD_ONS.key,
)

__all__ = [
    "ADD_ONS",
    "ASK_BEYOND",
    "AT_ONCE",
    "MONEY_ASKS_STAFF",
    "MOVE_CURRENCY",
    "MOVE_FEE",
    "MOVE_INCLUDES_TAX",
    "MOVE_TAX",
    "SETTING_KEYS",
    "STARTS",
]
