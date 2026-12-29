"""A service's allowance, the data bought for it and what a recount gives back.
The customer reads their own."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    helped,
    kept,
    kind,
    lets_go,
    link_outside,
    moment,
    none,
    quantity,
    reference,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_usage_rating.models import (
    CUSTOMER_CATALOG,
    AllowanceOrigin,
    AllowanceState,
    CreditState,
    MonthState,
    PlanAllowance,
    RatingRule,
    TopUpState,
    UsageAllowance,
    UsageCredit,
    UsageMonth,
    UsageTopUp,
)

WRITE = "usage_rating.allowance.write"
BUY = "usage_rating.data.buy"
APPROVE = "usage_rating.credit.approve"

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_PICKED = _SHOWN | Use.FILTER


def _customer() -> object:
    return link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite=CUSTOMER_CATALOG,
        uses=_PICKED,
    )


def _own(*fields: str) -> tuple[object, ...]:
    return (
        shown_to(
            CUSTOMER,
            fields=fields,
            account="customer_id",
            own_only="whether somebody who helps sees it is not decided",
            area="service",
        ),
    )


existing(
    UsageAllowance,
    kind(
        "usage_allowance",
        "Data allowance",
        read="usage_rating.allowance.read",
        change=WRITE,
        lifecycle=steps(
            "state",
            start="active",
            actions=(
                action(
                    "buy_data",
                    "Buy data",
                    right=BUY,
                    from_states=("active",),
                    ask={"gigabytes": whole("Gigabytes", minimum=1)},
                    undone_by="can't be undone, because bought data is owed for",
                ),
                action(
                    "differ",
                    "Give this service its own allowance",
                    right=WRITE,
                    from_states=("active",),
                    reason=True,
                    ask={"included_gigabytes": whole("Included, GB", minimum=0)},
                    undone_by="rejoin_plan",
                ),
                lets_go(
                    action(
                        "end_allowance",
                        "End the allowance after this month",
                        right=WRITE,
                        from_states=("active",),
                        reason=True,
                        undone_by="rejoin_plan",
                    )
                ),
                action(
                    "rejoin_plan",
                    "Back to the plan",
                    right=WRITE,
                    from_states=("active",),
                    reason=True,
                    undone_by="differ",
                ),
            ),
            running=("active",),
        ),
        ends="ends_from",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="effective_from",
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "included_bytes",
                    "most_extra_bytes",
                    "effective_from",
                    "ends_from",
                    "price_per_gigabyte",
                    "currency",
                    "this_month_words",
                    "used_this_month",
                    "left_this_month",
                ),
                account="customer_id",
                actions=("buy_data",),
                needs="services",
                follows={"buy_data": "Charge extra data"},
                area="service",
            ),
        ),
    ),
    private=("rule_id", "service_id"),
    customer_id=_customer(),
    included_bytes=whole("Included, bytes", uses=_SHOWN),
    most_extra_bytes=whole("Most extra, bytes", uses=_SHOWN),
    effective_from=day("From", uses=_PICKED | Use.SORT),
    ends_from=day("No longer from", uses=_PICKED),
    price_per_gigabyte=amount("Price per extra GB", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
    state=choice("Status", AllowanceState, uses=_PICKED),
    origin=choice("From", AllowanceOrigin, uses=_PICKED),
    reason=text("Why it differs", 255, uses=_SHOWN),
)

existing(
    UsageTopUp,
    kind(
        "usage_bought_data",
        "Data purchase",
        plural="Bought data",
        read="usage_rating.bought_data.read",
        change=BUY,
        lifecycle=none("made usable by its payment"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="period_start",
        shown=_own("period_start", "bytes", "state", "price", "currency"),
        ends=kept("Bought and paid for."),
    ),
    private=("service_id", "source_ref", "ordered_at"),
    customer_id=_customer(),
    period_start=day("Month", uses=_PICKED | Use.SORT),
    bytes=whole("Bought, bytes", uses=_SHOWN),
    state=choice("Status", TopUpState, uses=_PICKED),
    price=amount("Price", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
)

existing(
    UsageCredit,
    kind(
        "usage_credit",
        "Data credit",
        read="usage_rating.credit.read",
        change=APPROVE,
        lifecycle=none("a person's yes moves it, with billing's credit note"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="period_start",
        shown=_own("period_start", "gigabytes", "state", "price", "currency"),
        ends=kept("Money given back, with who agreed."),
    ),
    private=(
        "service_id",
        "obligation_id",
        "raised_at",
        "refused_reason",
        "decided_by",
    ),
    customer_id=_customer(),
    period_start=day("Month", uses=_PICKED | Use.SORT),
    gigabytes=quantity("Gigabytes", uses=_SHOWN),
    state=choice("Status", CreditState, uses=_PICKED),
    price=amount("Amount before tax", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
)

existing(
    UsageMonth,
    kind(
        "usage_month",
        "Month of use",
        plural="Months of use",
        read="usage_rating.month.read",
        change=WRITE,
        lifecycle=none("written by the monthly run"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="period_start",
        ends=kept("What came of the month is not taken away."),
    ),
    service_id=reference(
        "Service",
        why="a service, where services are installed",
        of="services.service",
        uses=_PICKED,
    ),
    period_start=day("Month", uses=_PICKED | Use.SORT),
    state=choice("What came of it", MonthState, uses=_PICKED),
    uncharged=flag("Not charged", False, uses=_PICKED),
    amount=amount("Amount before tax", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
    detail=text("What went wrong", 120, uses=_SHOWN),
    settled_as=text("Settled as", 16, uses=_SHOWN),
    settled_on=moment("Settled on", uses=_SHOWN),
    part_month_choice=text("How the split month was settled", 16, uses=_SHOWN),
)

PLAN_WRITE = "usage_rating.plan_allowance.write"
PRICE_WRITE = "usage_rating.price.write"

existing(
    PlanAllowance,
    kind(
        "plan_allowance",
        "Plan allowance",
        read="usage_rating.plan_allowance.read",
        change=PLAN_WRITE,
        lifecycle=none("a change is a new record with its own from-day"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="plan_code",
        ends=kept("Services got their allowance from it."),
        never_from_file="It decides what a service is charged, from its own day.",
    ),
    forms=True,
    private=("plan_id",),
    plan_code=text("Plan code", 80, uses=_PICKED | Use.SORT | Use.CREATE),
    included_bytes=whole("Included, bytes", uses=_SHOWN | Use.CREATE),
    most_extra_bytes=whole("Most extra, bytes", uses=_SHOWN | Use.CREATE),
    price_code=text("Price code", 80, uses=_SHOWN | Use.CREATE),
    effective_from=day("From", uses=_PICKED | Use.SORT | Use.CREATE),
)

existing(
    RatingRule,
    kind(
        "usage_price",
        "Data price",
        read="usage_rating.price.read",
        change=PRICE_WRITE,
        lifecycle=none("a new price is a new record with its own from-day"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends=kept("A new price is a new record."),
        never_from_file="It decides what data costs, from its own day.",
    ),
    forms=True,
    private=("meter_code", "unit", "effective_until"),
    code=text("Price code", 80, uses=_PICKED | Use.SORT | Use.CREATE),
    unit_price=amount("Price per GB", currency="currency", uses=_SHOWN | Use.CREATE),
    currency=currency("Currency", uses=_SHOWN | Use.CREATE),
    effective_from=helped(
        moment("From", uses=_PICKED | Use.SORT | Use.CREATE),
        "A month is charged at the price of its first day: a price dated later in "
        "a month starts with the next month.",
    ),
)

__all__ = ["APPROVE", "BUY", "PLAN_WRITE", "PRICE_WRITE", "WRITE"]
