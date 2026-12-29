"""Sales' choices per company."""

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import select

from dotmac_sales.models import LeadSource

PUBLIC_ASKS_ADDRESS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="public_asks_address",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Public lead forms ask for the address",
    description="An area from the list, the street and, if allowed, the point.",
)


def _a_source_to_show(db: Any, tenant_id: UUID | None, value: object) -> None:
    """A stranger reads only what was marked, so something must be."""
    if value and not db.scalar(
        select(LeadSource.id)
        .where(
            LeadSource.tenant_id == tenant_id,
            LeadSource.public_label.is_not(None),
            LeadSource.public_label != "",
        )
        .limit(1)
    ):
        raise ValueError("mark a lead source to show on public forms first")


PUBLIC_ASKS_HEARD: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="public_asks_heard",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Public lead forms ask how they heard of us",
    description=(
        "Lists the lead sources marked for public forms and the names of "
        "running campaigns."
    ),
    write_check=_a_source_to_show,
)


def _needs_a_limit(db: Any, tenant_id: UUID | None, value: object) -> None:
    """Without a limit per visitor somebody can ask out the whole area."""
    if value and not resolve(db, PUBLIC_ANSWERS_A_DAY, tenant_id=tenant_id):
        raise ValueError("set the answers one visitor gets a day first")


def _keeps_the_limit(db: Any, tenant_id: UUID | None, value: object) -> None:
    if not value and resolve(db, PUBLIC_COVERAGE_SAID, tenant_id=tenant_id):
        raise ValueError("switch off telling visitors first")


PUBLIC_ANSWERS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="public_answers_a_day",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    max_value=1000,
    label="Coverage answers one visitor gets a day",
    description="0 is none set: visitors are only told it will be checked.",
    write_check=_keeps_the_limit,
)
# a stranger learns whether an address is served: each company switches it on
PUBLIC_COVERAGE_SAID: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="public_coverage_answer",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Tell visitors whether we serve their address",
    description="Off: everybody is told it will be checked. Never a reason.",
    write_check=_needs_a_limit,
)

ORDER_PAY_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_pay_percent",
    value_type=SettingValueType("integer"),
    default=100,
    min_value=0,
    max_value=100,
    label="Paid before an order is confirmed, percent",
    description="100 is all of it; 0 confirms an order as soon as it is accepted.",
)

ORDER_UNPAID_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_unpaid_days",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    max_value=365,
    label="Days until an order nobody paid ends",
    description=(
        "Only an order with no money at all that could have been paid, counted "
        "from the later of the order and this change. Set it longer than it takes "
        "to enter the bank statement. 0: it waits until ended by hand."
    ),
)

ORDER_HOLD_UNKNOWN_COVERAGE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_hold_unknown_coverage",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Hold a paid order when coverage is not known",
    description=(
        "The rule where the plan sold doesn't say whether it needs a check. A "
        "person looks before it goes on, also where the order has no place or "
        "nothing answers for coverage. No payment is refused."
    ),
)

ORDER_PAY_LINK: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_pay_link",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Send a pay link when an order waits for payment",
    description="Needs a payment connection and the application's address.",
)

CUSTOMER_REQUESTS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="customer_requests",
    value_type=SettingValueType("boolean"),
    default=False,
    label="An enquiry may be accepted as a new customer",
    description="Opens a customer account before anything is sold: by a person, "
    "or by a rule where nobody else looks like the same.",
)

RULE_ACCOUNTS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="rule_accounts_a_day",
    value_type=SettingValueType("integer"),
    default=20,
    min_value=0,
    max_value=1000,
    label="Customer accounts a rule may open in a day",
    description="Counted over 24 hours. 0: a rule opens none.",
)

PLAN_CHOICE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A visitor who asks may choose a plan and pay",
    description="A link goes to the e-mail address typed in a public form.",
)

PLAN_CHOICE_LIMIT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_limit",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    max_value=1_000_000_000,
    label="A choice above this amount goes to a salesperson",
    description="The first bill with VAT. 0: every choice goes to a salesperson.",
)

PLAN_CHOICE_OPEN_ORDERS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_open_orders",
    value_type=SettingValueType("integer"),
    default=1,
    min_value=1,
    max_value=20,
    label="Orders one person may have waiting for payment",
    description="Further choices are refused until one is paid or ends.",
)

PLAN_CHOICE_UNPAID_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_unpaid_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=365,
    label="Days until a chosen plan nobody paid ends",
    description="Only for orders a visitor made by choosing a plan.",
)

PLAN_CHOICE_CLOSE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_close_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=365,
    label="Days after a chosen plan's order ended before its unused account closes",
    description="Time for staff to write the right order first.",
)

PLAN_CHOICE_LINKS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_links_a_day",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=100,
    label="Links a day to choose a plan, to one e-mail address",
    description="Past this the enquiry is taken and no link is sent.",
)

PLAN_CHOICE_ORDERS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_orders_a_day",
    value_type=SettingValueType("integer"),
    default=20,
    min_value=0,
    max_value=100_000,
    label="Orders a day made by choosing a plan",
    description="Past this a choice goes to a salesperson. 0: every one does.",
)

PLAN_CHOICE_NOT_INCLUDED: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="plan_choice_not_included",
    value_type=SettingValueType("string"),
    default="Installation and equipment are not included in this price.",
    label="Said where a plan is chosen: what the price leaves out",
    description="Empty: nothing is said.",
)

ORDER_HOW_TO_PAY: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_how_to_pay",
    value_type=SettingValueType("string"),
    default="Ask us how to pay this order.",
    label="How to pay, where no pay link is sent",
    description="Shown on an order that waits for payment.",
)

TELL_KEPT_MONTHS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="tell_kept_months",
    value_type=SettingValueType("integer"),
    default=12,
    min_value=1,
    max_value=60,
    label="Months an ask to be told is kept",
    description="Then it is deleted, told or not.",
)

LEAD_DEDUP: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="lead_dedup",
    value_type=SettingValueType("boolean"),
    default=True,
    label="One open lead per person and pipeline",
    description="A second lead opens the newest one instead.",
)


ORDER_TAX_CATEGORY: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="order_tax_category",
    value_type=SettingValueType("string"),
    default="standard",
    label="Tax category of an order's invoice lines",
    description="Billing works the tax out from it; a different total is refused.",
)


SIGN_REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="sign_reminder_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days between asking a customer to sign an order",
    description="0 asks once and never reminds.",
)


CLOSE_OPEN_ORDERS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="close_open_orders",
    value_type=SettingValueType("string"),
    default="warn",
    label="Orders not delivered when a customer is closed",
    description="nothing, warn, or block: not closed while any stands.",
    allowed={"nothing", "warn", "block"},
)


LEAD_QUIET_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="lead_quiet_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days without contact before a lead's owner is reminded",
    description="0 never reminds.",
)


UNTAKEN_TELL_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="untaken_tell_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    label="Days after agreement in which an untaken line's seller is told",
    description="Older ones stand on the order's line only.",
)


INBOX_ANSWER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="inbox_answer_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=31,
    label="Days back an Inbox answer still counts as the first contact",
    description="An older answer changes no figure.",
)


CONFIRM_EVERY_YES: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="confirm_every_yes",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Confirm every yes",
    description="A yes typed on a form counts only after a press on a link sent "
    "to that address, also where the address is new to us.",
)

ASK_TO_CONFIRM_YES: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="ask_to_confirm_yes",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Ask to confirm a yes",
    description="Where a yes typed on a form doesn't count yet, send one message "
    "to that address with a link to confirm it.",
)

YES_ASK_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="yes_ask_days",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=1,
    max_value=3650,
    label="Days a waiting entry may still be asked to confirm a yes",
    description="How often one address is asked is set on Persons and companies.",
)

YES_ASKS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="yes_asks_a_day",
    value_type=SettingValueType("integer"),
    default=50,
    min_value=1,
    max_value=100000,
    label="Most messages a day asking to confirm a yes",
    description="Past this, nothing more is asked until a day has passed.",
)

YES_ASKS_A_VISITOR: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="yes_asks_a_visitor",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=0,
    max_value=1000,
    label="Most forms a day from one visitor that send a yes to be confirmed",
    description="Past this, that visitor's entries send no such message.",
)

LOST_WITHDRAWS_QUOTES: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="lost_withdraws_quotes",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Losing a lead withdraws its sent quotes",
    description=(
        "What the question on 'Lost' opens with. A quote left open stays valid "
        "until its date, and accepting it wins the lead again."
    ),
)

INBOX_ANSWER_COUNTS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("sales"),
    key="inbox_answer_counts",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A first answer in the Inbox counts as the lead's first contact",
    description="It only measures: the lead's stage does not change.",
)

SPECS: Final = (
    INBOX_ANSWER_COUNTS,
    INBOX_ANSWER_DAYS,
    UNTAKEN_TELL_DAYS,
    LOST_WITHDRAWS_QUOTES,
    CONFIRM_EVERY_YES,
    ASK_TO_CONFIRM_YES,
    YES_ASK_DAYS,
    YES_ASKS_A_DAY,
    YES_ASKS_A_VISITOR,
    LEAD_QUIET_DAYS,
    LEAD_DEDUP,
    ORDER_TAX_CATEGORY,
    SIGN_REMINDER_DAYS,
    CLOSE_OPEN_ORDERS,
    PUBLIC_ASKS_ADDRESS,
    PUBLIC_ASKS_HEARD,
    PUBLIC_COVERAGE_SAID,
    PUBLIC_ANSWERS_A_DAY,
    TELL_KEPT_MONTHS,
    ORDER_PAY_PERCENT,
    ORDER_UNPAID_DAYS,
    ORDER_HOLD_UNKNOWN_COVERAGE,
    ORDER_HOW_TO_PAY,
    CUSTOMER_REQUESTS,
    RULE_ACCOUNTS_A_DAY,
    PLAN_CHOICE,
    PLAN_CHOICE_LIMIT,
    PLAN_CHOICE_OPEN_ORDERS,
    PLAN_CHOICE_UNPAID_DAYS,
    PLAN_CHOICE_CLOSE_DAYS,
    PLAN_CHOICE_LINKS_A_DAY,
    PLAN_CHOICE_ORDERS_A_DAY,
    PLAN_CHOICE_NOT_INCLUDED,
)
register_specs(list(SPECS))

__all__ = ["LEAD_DEDUP", "ORDER_TAX_CATEGORY", "SPECS"]
