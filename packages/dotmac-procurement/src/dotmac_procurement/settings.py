"""What an administrator may set for purchasing."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

AREA: Final = "procurement"

OVER_RECEIPT_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="over_receipt_percent",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=10,
    label="Receiving more than ordered (percent)",
    description="How far a goods receipt may go above the ordered quantity.",
)

QUOTES_SEALED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="quotes_sealed_until_closing",
    value_type=SettingValueType.boolean,
    default=True,
    label="Quotes are seen only after closing",
    description="Said when a request goes out, and kept for that request.",
)

ASSET_LINES: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="asset_lines",
    value_type=SettingValueType.boolean,
    default=False,
    label="Ordered goods may become assets",
    description="Off: a line that says so cannot be received.",
)

OVER_ESTIMATE_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="quote_over_estimate_percent",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=100,
    label="Quote above the estimate (percent)",
    description="A chosen quote further above the purchase request's estimate "
    "is approved as above the estimate, with both amounts shown.",
)

LOW_STOCK_ORDER_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="low_stock_order_percent",
    value_type=SettingValueType.integer,
    default=200,
    min_value=101,
    max_value=1000,
    label="Buying for low stock: fill up to (percent of the low mark)",
    description="A request made for a low stock level asks for this, less what "
    "is free. The quantity can be changed before it is sent.",
)

RETURN_APPROVAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="return_needs_approval",
    value_type=SettingValueType.boolean,
    default=False,
    label="A return to a supplier is approved before it is sent",
    description="A line changed after the approval asks for it again. "
    "Without the Approvals module one person with the right to approve does so "
    "alone, once, and no amount limit applies.",
)

ORDER_FILE_RECEIVED_BEFORE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="order_file_received_before",
    value_type=SettingValueType.boolean,
    default=True,
    label="Orders from a file may be partly received before",
    description="On: only what is still to come is ordered. Off: an order with "
    "anything received before is not taken from a file.",
)

ORDER_NEEDS_APPROVAL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="order_needs_approved_supplier",
    value_type=SettingValueType.string,
    default="off",
    allowed={"off", "warn", "refuse"},
    label="An order needs an approved supplier",
    description="Warn: the order's list says so. Refuse: no order is made or sent.",
)

PROOF_KINDS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="supplier_proof_kinds",
    value_type=SettingValueType.string,
    default=("Documents, Tax clearance, Pension, ITF, NSITF, Registration certificate"),
    label="Proofs a supplier may give (commas between)",
)

APPROVAL_REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="supplier_approval_reminder_days",
    value_type=SettingValueType.integer,
    default=30,
    min_value=0,
    max_value=365,
    label="Remind of an ending approval or proof (days before; 0 never)",
)

CONTRACT_REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="supplier_contract_reminder_days",
    value_type=SettingValueType.integer,
    default=60,
    min_value=0,
    max_value=365,
    label="Remind of an ending contract (days before; 0 never)",
)

ENDED_PROOF_ENDS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="ended_proof_ends_approval",
    value_type=SettingValueType.boolean,
    default=True,
    label="An ended proof ends the approval",
)

CONTRACT_VALUE_RULE: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="order_over_contract_value",
    value_type=SettingValueType.string,
    default="warn",
    allowed={"off", "warn", "refuse"},
    label="Ordering over a contract's value",
    description="Warn: the contract says so. Refuse: such an order is not sent.",
)

#: Those of the suppliers' own page, with the widget each is set by.
SUPPLIER_SPECS: Final = (
    (ORDER_NEEDS_APPROVAL, "choice"),
    (PROOF_KINDS, "text"),
    (ENDED_PROOF_ENDS, "switch"),
    (CONTRACT_VALUE_RULE, "choice"),
    (APPROVAL_REMINDER_DAYS, "number"),
    (CONTRACT_REMINDER_DAYS, "number"),
)

SPECS: Final = (
    RETURN_APPROVAL,
    ORDER_FILE_RECEIVED_BEFORE,
    OVER_RECEIPT_PERCENT,
    QUOTES_SEALED,
    ASSET_LINES,
    OVER_ESTIMATE_PERCENT,
    LOW_STOCK_ORDER_PERCENT,
)

register_specs([*SPECS, *(spec for spec, _ in SUPPLIER_SPECS)])

__all__ = [
    "AREA",
    "ASSET_LINES",
    "ORDER_FILE_RECEIVED_BEFORE",
    "OVER_ESTIMATE_PERCENT",
    "OVER_RECEIPT_PERCENT",
    "RETURN_APPROVAL",
    "QUOTES_SEALED",
    "SPECS",
]
