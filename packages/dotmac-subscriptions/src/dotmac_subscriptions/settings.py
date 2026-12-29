"""The settings of charges, take-overs, sold lines and pauses."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

RENEWAL_LOOKBACK_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="run.lookback_days",
    value_type=SettingValueType("integer"),
    default=35,
    label="Charge a missed period for this many days",
    description="A period that fell due longer ago is listed, not charged.",
    min_value=1,
    max_value=400,
)


def _yes_no(key: str, default: bool, label: str, description: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=SettingDomain("subscriptions"),
        key=key,
        value_type=SettingValueType("boolean"),
        default=default,
        label=label,
        description=description,
    )


INVOICE_WAITING = _yes_no(
    "run.invoice_waiting",
    True,
    "Invoice a waiting service when it is due",
    "A waiting service billed after use is charged and becomes active. "
    "One that starts when installed is charged from that day.",
)
ADD_ON_AFTER_PAYMENT = _yes_no(
    "add_on.on_after_payment",
    True,
    "An add-on paid ahead is on only once it is paid",
    "Off: it is on from its first day, paid or not.",
)
COUNT_FROM: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="count.from",
    value_type=SettingValueType("string"),
    default="order",
    label="Days and money of a service that waits for installation count from",
    description="order: the day it was ordered. works: the day it works.",
    allowed=frozenset({"order", "works"}),
)
PLAN_SPEED_KINDS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="plan.speed_kinds",
    value_type=SettingValueType("string"),
    default="internet",
    label="Kinds of service whose plan says its speeds",
    description="Separated by commas. Such a plan is not sold without them.",
)
TAKE_OVER = _yes_no(
    "take_over.allowed",
    False,
    "Allow another customer to take over a service",
    "The service goes to the other customer as it is; the first one's "
    "subscription ends.",
)
HANDOVER_OWN_BY_ANOTHER = _yes_no(
    "handover.own_by_another",
    False,
    "Somebody else says who charges your own service",
    "On: a person can't say it for a service of their own while somebody else "
    "can. Every press is in the history with who pressed, either way.",
)
HANDOVER_ALLOWED = _yes_no(
    "handover.allowed",
    False,
    "Hand services over to charging here",
    "A person says the last day another system charged a service, or that it "
    "is charged there from now on; also from a file. Off: every handover is "
    "refused.",
)
TAKE_OVER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="take_over.days_before_active",
    value_type=SettingValueType("integer"),
    default=0,
    label="Days a taken-over service runs before the new customer's starts",
    description=("0: it is held until the new customer's subscription is active."),
    min_value=0,
    max_value=90,
)
BUY_AHEAD: Final = _yes_no(
    "prepaid.buy_ahead",
    False,
    "Let the next prepaid period be paid ahead",
    "A customer or staff can set money aside for one next period, at the price"
    " shown then.",
)
PREPAID_AFTER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="prepaid.after_days",
    value_type=SettingValueType("integer"),
    default=0,
    label="Say after the renewal day, within days",
    description="Whether a prepaid service renewed or stopped, said at most this"
    " many days after its paid time ended; 0 says nothing.",
    min_value=0,
    max_value=30,
)


PREPAID_WARN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="prepaid.warn_days",
    value_type=SettingValueType("integer"),
    default=3,
    label="Warn before stopping prepaid, days",
    description=(
        "Days before the paid time ends. A service "
        "whose payment went back stops this many full days after its customer "
        "was told, never sooner than 24 hours."
    ),
    min_value=1,
    max_value=90,
)
UNREACHED_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="prepaid.unreached_days",
    value_type=SettingValueType("integer"),
    default=3,
    label="Tell staff about a customer not reached after, days",
    description=(
        "A payment went back and the customer could not be told that the service "
        "stops: after this many days staff are told and a person decides."
    ),
    min_value=0,
    max_value=90,
)
UNREACHED_ROLES: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="prepaid.unreached_roles",
    value_type=SettingValueType("string"),
    # those the pack lets stop a service, and who keeps customers' accounts
    default="agent,supervisor,network_operator,receivables_clerk",
    label="Roles told about a customer not reached (codes, comma separated)",
)


def _text(
    key: str, default: str, label: str, allowed: frozenset[str] | None = None
) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain("subscriptions"),
        key=key,
        value_type=SettingValueType("string"),
        default=default,
        label=label,
        allowed=allowed,
    )


def _count(
    key: str, default: int, label: str, highest: int, lowest: int = 0
) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain("subscriptions"),
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        min_value=lowest,
        max_value=highest,
    )


SOLD_INVOICE_EVERY = _text(
    "sold.invoice_every",
    "month:1",
    "A sold plan is invoiced every",
    frozenset({"month:1", "month:3", "month:6", "year:1"}),
)
SOLD_BILLED = _text(
    "sold.billed", "advance", "A sold plan is billed", frozenset({"advance", "arrears"})
)
SOLD_TAX_CATEGORY = _text("sold.tax_category", "", "VAT category of a sold plan")
END_NOTICE_ROLES = _text(
    "end.notice_roles", "admin", "Staff roles told when a service is set to end"
)
SOLD_IN_ENFORCED = _yes_no(
    "plan.sold_in_enforced",
    True,
    "A plan is sold only in the regions it names",
    "Off: staff are warned and may go on.",
)
END_NOTICE_DAYS = _count(
    "end.notice_days", 0, "Days of notice for ending, where a plan says none", 366
)
END_NOTICE_ENFORCED = _yes_no(
    "end.notice_enforced",
    True,
    "A request to end must give the days of notice",
    "Off: the days are shown, and any day is taken.",
)
SETUP_NEVER_RAN: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="setup.never_ran",
    value_type=SettingValueType("string"),
    default="ask",
    label="A paid one-time price of a service that never ran",
    description="ask: staff say for each. give_back: it goes back to the account "
    "as unused money. keep: it stays paid.",
    allowed=frozenset({"ask", "give_back", "keep"}),
)
PAUSE_MAX_DAYS = _count(
    "pause.max_days", 30, "Longest a customer may pause, days", 366, 1
)
PAUSE_PER_YEAR = _count(
    "pause.max_per_year", 0, "Pauses a customer may make a year, 0 any number", 366
)
PAUSE_APART = _count("pause.days_between", 0, "Days between a customer's pauses", 366)
PAUSE_CHARGED = _yes_no(
    "pause.charged",
    False,
    "Charge as usual while a customer has paused",
    "Off: nothing is asked for a paused service.",
)
PAUSE_MOVES_PAID_DAYS = _yes_no(
    "pause.moves_paid_days",
    True,
    "Move paid days on after a pause",
    "What was paid ahead is kept for after the pause.",
)
DISCOUNT_NOTICE_DAYS = _count(
    "discount.notice_days",
    7,
    "Announce the ordinary price before a discount ends, days; 0 none",
    90,
)
PRICE_NOTICE_DAYS = _count(
    "price.notice_days",
    30,
    "Days of notice before a running service's price rises",
    365,
)
PRICE_TELL_LOWER = _yes_no(
    "price.tell_lower",
    True,
    "Tell customers of a lower price",
    "A lower price takes effect either way; this says it to the customer.",
)
MONTH_NOT_BILLED: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="month.not_billed",
    value_type=SettingValueType("string"),
    default="warn",
    label="A voided or credited period not billed, at month close",
    description="nothing, or warn: it never stops the close.",
    allowed={"nothing", "warn"},
)
PRICE_CONTRACT_HOLDS = _yes_no(
    "price.contract_holds",
    True,
    "A signed contract holds the price",
    "A service under a signed contract keeps its price while the contract runs.",
)
PRICE_CARRIED_AGREED = _yes_no(
    "price.carried_is_agreed",
    True,
    "A carried-over price counts as agreed",
    "A price brought along that was not said to be agreed never changes with "
    "the plan's.",
)
UPGRADE_LAPSE_DAYS = _count(
    "upgrade.lapse_days",
    7,
    "An unpaid upgrade stops waiting after, days",
    90,
    1,
)
UPGRADE_LATE_PAYMENT_DAYS = _count(
    "upgrade.late_payment_days",
    120,
    "A late payment still applies a stopped upgrade for, days; 0 never",
    3650,
)
CHANGE_SAME_FAMILY = _yes_no(
    "change.same_family",
    True,
    "A change of plan stays inside the plan's family",
    "In the portal. Staff may leave the family with a reason.",
)
CHANGE_SAME_SOLD_TO = _yes_no(
    "change.same_sold_to",
    True,
    "No change between home and business plans",
    "A plan sold to anyone is not limited.",
)
_SPECS = (
    CHANGE_SAME_FAMILY,
    CHANGE_SAME_SOLD_TO,
    UPGRADE_LAPSE_DAYS,
    UPGRADE_LATE_PAYMENT_DAYS,
    PRICE_NOTICE_DAYS,
    PRICE_TELL_LOWER,
    PRICE_CONTRACT_HOLDS,
    MONTH_NOT_BILLED,
    PRICE_CARRIED_AGREED,
    DISCOUNT_NOTICE_DAYS,
    PREPAID_WARN_DAYS,
    PREPAID_AFTER_DAYS,
    BUY_AHEAD,
    UNREACHED_DAYS,
    UNREACHED_ROLES,
    RENEWAL_LOOKBACK_DAYS,
    ADD_ON_AFTER_PAYMENT,
    INVOICE_WAITING,
    COUNT_FROM,
    END_NOTICE_DAYS,
    END_NOTICE_ENFORCED,
    SETUP_NEVER_RAN,
    PLAN_SPEED_KINDS,
    TAKE_OVER,
    TAKE_OVER_DAYS,
    HANDOVER_ALLOWED,
    HANDOVER_OWN_BY_ANOTHER,
    SOLD_INVOICE_EVERY,
    SOLD_BILLED,
    SOLD_TAX_CATEGORY,
    SOLD_IN_ENFORCED,
    END_NOTICE_ROLES,
    PAUSE_MAX_DAYS,
    PAUSE_PER_YEAR,
    PAUSE_APART,
    PAUSE_CHARGED,
    PAUSE_MOVES_PAID_DAYS,
)
register_specs(list(_SPECS))
SETTING_KEYS = tuple(spec.key for spec in _SPECS)

__all__ = [
    "ADD_ON_AFTER_PAYMENT",
    "CHANGE_SAME_FAMILY",
    "CHANGE_SAME_SOLD_TO",
    "DISCOUNT_NOTICE_DAYS",
    "HANDOVER_ALLOWED",
    "HANDOVER_OWN_BY_ANOTHER",
    "INVOICE_WAITING",
    "MONTH_NOT_BILLED",
    "PAUSE_APART",
    "PAUSE_CHARGED",
    "PAUSE_MAX_DAYS",
    "PAUSE_MOVES_PAID_DAYS",
    "PAUSE_PER_YEAR",
    "PREPAID_AFTER_DAYS",
    "PREPAID_WARN_DAYS",
    "PRICE_CARRIED_AGREED",
    "PRICE_CONTRACT_HOLDS",
    "PRICE_NOTICE_DAYS",
    "PRICE_TELL_LOWER",
    "RENEWAL_LOOKBACK_DAYS",
    "SETTING_KEYS",
    "SOLD_BILLED",
    "SOLD_INVOICE_EVERY",
    "SOLD_TAX_CATEGORY",
    "TAKE_OVER",
    "TAKE_OVER_DAYS",
    "UNREACHED_DAYS",
    "UNREACHED_ROLES",
    "UPGRADE_LAPSE_DAYS",
    "UPGRADE_LATE_PAYMENT_DAYS",
]
