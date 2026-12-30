"""What an administrator may set for the stock."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

AREA: Final = "inventory"

SALE_HOLD_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="sale_hold_days",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=365,
    label="Stock held for an order lapses after (days)",
    description="0: it is held until handed out or let go.",
)

TAKE_BACK: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="take_back_pieces",
    value_type=SettingValueType.boolean,
    default=False,
    label="Used pieces may be taken back by their serial number",
    description="Off: a piece that is out stays out.",
)

COUNT_APPROVAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="count_needs_approval",
    value_type=SettingValueType.boolean,
    default=False,
    label="A count with a large difference is approved before it is booked",
    description="A line changed after the approval asks for it again.",
)

COUNT_APPROVAL_ABOVE: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="count_approval_above",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=1_000_000_000,
    label="Count difference that needs approval (value above)",
    description="Shortages and surpluses added together, as they are valued. "
    "0: any difference.",
)

COUNT_SECOND_PERSON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="count_second_person",
    value_type=SettingValueType.boolean,
    default=False,
    label="A count is approved by somebody other than who counted",
    description="For the differences that need approval, by the value above.",
)

ISSUE_AFTER_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="issue_requests_after_hours",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=720,
    label="Book a confirmed issue of a material request after (hours)",
    description=(
        "Only one a person confirmed, a transfer to a van or another store too. "
        "0: never; the store books it."
    ),
)

STORE_APPROVE_BUY: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="store_request_approve_buy",
    value_type=SettingValueType.boolean,
    default=True,
    label="A request to buy is approved here before it is sent",
)

STORE_APPROVE_MATERIAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="store_request_approve_material",
    value_type=SettingValueType.boolean,
    default=False,
    label="A request for material is approved here before it is sent",
)

STORE_USUAL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="store_request_usual_store",
    value_type=SettingValueType.string,
    default="",
    label="Usual store asked (its code there)",
    description="Empty: the person chooses.",
)

STORE_NOT_TAKEN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="store_request_not_taken_days",
    value_type=SettingValueType.integer,
    default=1,
    min_value=1,
    max_value=60,
    label="A sent request nobody has taken is shown after (days)",
)

#: The request to another application's store has its own settings page.
STORE_SPECS: Final = (
    STORE_APPROVE_BUY,
    STORE_APPROVE_MATERIAL,
    STORE_USUAL,
    STORE_NOT_TAKEN_DAYS,
)

SPECS: Final = (
    SALE_HOLD_DAYS,
    TAKE_BACK,
    COUNT_APPROVAL,
    COUNT_APPROVAL_ABOVE,
    COUNT_SECOND_PERSON,
    ISSUE_AFTER_HOURS,
)

register_specs([*SPECS, *STORE_SPECS])

__all__ = [
    "AREA",
    "COUNT_APPROVAL",
    "COUNT_APPROVAL_ABOVE",
    "COUNT_SECOND_PERSON",
    "ISSUE_AFTER_HOURS",
    "SALE_HOLD_DAYS",
    "SPECS",
    "STORE_APPROVE_BUY",
    "STORE_APPROVE_MATERIAL",
    "STORE_NOT_TAKEN_DAYS",
    "STORE_SPECS",
    "STORE_USUAL",
    "TAKE_BACK",
]
