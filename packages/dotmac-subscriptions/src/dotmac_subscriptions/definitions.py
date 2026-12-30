"""Plan, plan version, price and subscription, said beside their tables.

A plan version and its prices are made by publishing, a subscription and its
terms by the contract commands; the pages read them, and a subscription's
status changes by its actions only."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    none,
    shown_to,
    steps,
    takes_access,
    text,
    whole,
)
from dotmac_kernel.record_numbers import numbered
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER

from dotmac_subscriptions.contract_end import contract_warning
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
)
from dotmac_subscriptions.next_hold import buy_works
from dotmac_subscriptions.statuses import (
    ENDED,
    CoverageCheck,
    NotCharged,
    SoldTo,
    SubscriptionStatus,
)

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_FOUND = _SHOWN | Use.SEARCH | Use.SORT
_PICKED = _SHOWN | Use.FILTER

PLAN_READ = "subscriptions.plan.read"
PLAN_WRITE = "subscriptions.plan.write"
READ = "subscriptions.subscription.read"
WRITE = "subscriptions.subscription.write"
ACTIVATE = "subscriptions.subscription.activate"
SUSPEND = "subscriptions.subscription.suspend"
CANCEL = "subscriptions.subscription.cancel"
BUY_AHEAD_RIGHT = "subscriptions.subscription.buy_ahead"
TAKE_OVER_RIGHT = "subscriptions.subscription.take_over"
KEEP_ON_RIGHT = "subscriptions.subscription.keep_on"
BILL_ON_RIGHT = "subscriptions.subscription.bill_on"
#: Say who charges a service; in no role of the pack.
SAY_CHARGED_RIGHT = "subscriptions.charged_elsewhere.say"
#: Load running services at moving in; asked with the start and price rights.
OPENING_RIGHT = "subscriptions.opening.load"

#: Setting or changing a price: asked on top of the plan's own right.
PLAN_PRICE = "subscriptions.plan.price"
PRICE_APPLY_RUNNING = "subscriptions.price.apply_running"
_TYPED = Use.CREATE
_PUBLISHED = none("put on sale and withdrawn by publishing a version")

existing(
    Offer,
    kind(
        "plan",
        "Plan",
        file_money=True,
        read=PLAN_READ,
        change=PLAN_WRITE,
        lifecycle=_PUBLISHED,
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("Subscriptions and invoices name it."),
    ),
    name=text("Name", 255, uses=_FOUND | _TYPED | Use.CHANGE),
    code=text("Code", 120, uses=_FOUND | _TYPED, fixed=True),
    description=text("Description", uses=_SHOWN | _TYPED | Use.CHANGE),
    unused_comes_back=flag(
        "Unused days come back", True, uses=_SHOWN | _TYPED | Use.CHANGE
    ),
    downgrade_gives_back=flag(
        "A cheaper plan credits the days left",
        False,
        uses=_SHOWN | _TYPED | Use.CHANGE,
    ),
    customers_may_choose=flag(
        "Customers may choose it", False, uses=_PICKED | _TYPED | Use.CHANGE
    ),
    never_stopped=flag(
        "Never stopped by itself for money",
        False,
        uses=_SHOWN | _TYPED | Use.CHANGE,
    ),
    family_id=link("plan_family", "Family", uses=_PICKED | _TYPED | Use.CHANGE),
    notice_days=whole("Notice to end, days", uses=_SHOWN | _TYPED | Use.CHANGE),
    is_add_on=flag("An add-on, sold on top of a service", False, uses=_PICKED | _TYPED),
    add_on_most=whole("Most of it on one service", uses=_SHOWN | _TYPED | Use.CHANGE),
    sold_to=choice(
        "Sold to", SoldTo, default=SoldTo.any, uses=_PICKED | _TYPED | Use.CHANGE
    ),
    coverage_check=choice(
        "Coverage check before an order goes on",
        CoverageCheck,
        default=CoverageCheck.company_rule,
        uses=_SHOWN | _TYPED | Use.CHANGE,
    ),
    status=text("Status", 24, uses=_PICKED),
    forms=True,
)

existing(
    OfferVersion,
    kind(
        "plan_version",
        "Plan version",
        read=PLAN_READ,
        change=PLAN_WRITE,
        lifecycle=_PUBLISHED,
        sees=THROUGH_PARENT,
        parent="offer_id",
        title="version",
        ends=kept("Agreed terms of what was sold."),
    ),
    offer_id=link("plan", "Plan", uses=_PICKED),
    version=whole("Version", uses=_SHOWN | Use.SORT),
    effective_from=moment("On sale from", uses=_PICKED | Use.SORT),
    effective_until=moment("On sale until", uses=_SHOWN),
    pricing_mode=text("Price is", 24, uses=_PICKED),
    charge_model_code=text("Charged as", 120, uses=_SHOWN),
    state=text("Status", 24, uses=_PICKED),
)

existing(
    OfferVersionPrice,
    kind(
        "plan_price",
        "Price",
        read=PLAN_READ,
        change=PLAN_WRITE,
        lifecycle=_PUBLISHED,
        sees=THROUGH_PARENT,
        parent="offer_version_id",
        title="price_key",
        ends=kept("Agreed terms of what was sold."),
    ),
    offer_version_id=link("plan_version", "Plan version", uses=_PICKED),
    price_key=text("Price", 120, uses=_FOUND),
    amount=amount("Amount", currency="currency", uses=_SHOWN | Use.SORT),
    currency=currency("Currency", uses=_PICKED),
)


_LAST = day("Last day")
_WHY_LEFT = link("end_reason", "Why they leave")


def _step(
    code: str,
    label: str,
    right: str,
    froms: tuple[str, ...],
    to: str,
    *,
    reason: bool = True,
    sets: tuple[str, ...] = (),
    ask: dict[str, object] | None = None,
    works_out: Callable[..., Any] | None = None,
    optional: tuple[str, ...] = (),
    **more: Any,
):
    return action(
        code,
        label,
        right=right,
        from_states=froms,
        to=to,
        reason=reason,
        sets=sets,
        ask=ask,
        optional=optional,
        works_out=works_out,
        **more,
    )


_RUNNING = tuple(s.value for s in SubscriptionStatus if s.value not in ENDED)

#: Stopped, expired and hidden are set by no page: an import carries them over.
SUBSCRIPTION_STEPS = (
    _step(
        "activate",
        "Activate",
        ACTIVATE,
        ("waiting", "blocked", "suspended", "paused", "stopped", "disabled"),
        "active",
        reason=False,
        undone_by="suspend",
    ),
    takes_access(
        _step(
            "suspend",
            "Suspend",
            SUSPEND,
            ("active", "blocked"),
            "suspended",
            undone_by="activate",
        )
    ),
    takes_access(
        _step(
            "block",
            "Block",
            SUSPEND,
            ("active", "suspended"),
            "blocked",
            undone_by="activate",
        )
    ),
    lets_go(
        _step(
            "pause",
            "Pause",
            WRITE,
            ("active",),
            "paused",
            sets=("paused_until",),
            undone_by="resume",
        )
    ),
    # lifts the customer's own pause and nothing else
    _step(
        "resume",
        "Resume",
        WRITE,
        ("paused",),
        "active",
        reason=False,
        undone_by="pause",
    ),
    takes_access(
        _step(
            "disable",
            "Disable",
            WRITE,
            ("waiting", "active", "blocked", "suspended", "paused", "stopped"),
            "disabled",
            undone_by="activate",
        )
    ),
    takes_access(
        _step(
            "end",
            "End",
            CANCEL,
            _RUNNING,
            "cancelled",
            ask={"leaving_reason": _WHY_LEFT},
            optional=("leaving_reason",),
            works_out=contract_warning,
            undone_by="can't be undone, because a new subscription is started instead",
        )
    ),
    # A fixed contract that is over; the run does it, staff may.
    takes_access(
        _step(
            "expire",
            "Expire",
            CANCEL,
            ("active", "suspended"),
            "expired",
            undone_by="can't be undone, because a new subscription is started instead",
        )
    ),
    _step(
        "archive",
        "Archive",
        WRITE,
        ("cancelled", "expired"),
        "archived",
        undone_by="can't be undone, because an ended subscription does not run "
        "again; a new one is started instead",
    ),
    # the customer's wish; nothing stops by itself
    lets_go(
        _step(
            "ask_to_end",
            "Ask to end it",
            WRITE,
            _RUNNING,
            "",
            reason=False,
            ask={"last_day": day("Wished last day")},
            undone_by="withdraw_end",
        )
    ),
    _step(
        "withdraw_end",
        "Keep my service",
        WRITE,
        _RUNNING,
        "",
        reason=False,
        undone_by="ask_to_end",
    ),
    lets_go(
        _step(
            "end_on",
            "End on a day",
            CANCEL,
            _RUNNING,
            "",
            ask={"last_day": _LAST, "leaving_reason": _WHY_LEFT},
            optional=("leaving_reason",),
            works_out=contract_warning,
            undone_by="keep_running",
        )
    ),
    lets_go(
        _step(
            "suspend_on",
            "Suspend on a day",
            SUSPEND,
            ("active", "blocked"),
            "",
            ask={"last_day": _LAST},
            undone_by="keep_running",
        )
    ),
    _step(
        "keep_running",
        "Drop the planned day",
        CANCEL,
        _RUNNING,
        "",
        reason=False,
        undone_by=(
            "can't be undone, because the end or suspension is planned again if wanted"
        ),
    ),
    # one period, at the price shown; the money is only held
    _step(
        "buy_next_period",
        "Pay for the next period",
        BUY_AHEAD_RIGHT,
        ("active",),
        "",
        reason=False,
        works_out=buy_works,
        undone_by="take_back_next_period",
    ),
    _step(
        "take_back_next_period",
        "Take back what is paid ahead",
        BUY_AHEAD_RIGHT,
        _RUNNING,
        "",
        reason=False,
        undone_by=(
            "can't be undone, because the agreed price is gone; paying ahead "
            "again is at the price shown then"
        ),
    ),
)

_OWN_FIELDS = (
    "service_number",
    "description",
    "status",
    "connection_kind",
    "started_on",
    "paused_until",
    "ended_on",
    "notice_days",
    "end_asked_on",
    "planned_on",
    "earliest_end",
)

existing(
    SubscriptionContract,
    kind(
        "subscription",
        "Subscription",
        read=READ,
        change=WRITE,
        lifecycle=steps(
            "status",
            start=SubscriptionStatus.waiting.value,
            actions=SUBSCRIPTION_STEPS,
            running=_RUNNING,
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="service_number",
        shown=(
            shown_to(
                CUSTOMER,
                fields=_OWN_FIELDS,
                account="customer_id",
                actions=(
                    "pause",
                    "resume",
                    "ask_to_end",
                    "withdraw_end",
                    "buy_next_period",
                    "take_back_next_period",
                ),
                needs="services",
                # pause and resume switch the service at once: own account only.
                # Resume has no switch: nobody is left paused
                acting={"ask_to_end": "requests", "withdraw_end": "requests"},
                switches={
                    "Customers pause their own service": ("pause",),
                    "Customers pay ahead for the next period": ("buy_next_period",),
                },
                starts_on=("ask_to_end",),
                always=("resume", "withdraw_end", "take_back_next_period"),
                area="service",
            ),
            shown_to(RESELLER, fields=_OWN_FIELDS, account="customer_id"),
        ),
        never_from_file="A running subscription starts charging: not from a file.",
        ends=kept("A subscription is ended and archived, never removed."),
    ),
    forms=True,
    service_number=numbered("Service number", series="service", prefix="SVC"),
    # on the service's page only: who left and why is a list of its own
    end_reason_id=link("end_reason", "Why they left", uses=Use.PAGE),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=_PICKED | _TYPED,
    ),
    description=text("Description", 255, uses=_FOUND | _TYPED | Use.CHANGE),
    status=choice(
        "Status",
        SubscriptionStatus,
        default=SubscriptionStatus.waiting,
        uses=_PICKED,
    ),
    causes=text("Why it is off", 255, uses=_SHOWN),
    never_stopped_reason=text("Reason for its own stop rule", 255, uses=_SHOWN),
    # descriptive; a sold service has none until somebody says it
    connection_kind=text("Kind of connection", 80, uses=_PICKED | _TYPED | Use.CHANGE),
    started_on=day("Started", uses=_PICKED | Use.SORT),
    paused_until=day("Paused until", uses=_PICKED),
    not_charged=choice("Not charged because", NotCharged, uses=_PICKED),
    ended_on=day("Ended", uses=_PICKED | Use.SORT),
    notice_days=whole("Notice to end, days", uses=_SHOWN),
    end_asked_on=day("Asked to end on", uses=_PICKED | Use.SORT),
    agreed_last_day=day("Agreed last day", uses=_SHOWN),
    planned_step=text("Planned", 8, uses=_PICKED),
    planned_on=day("Planned last day", uses=_PICKED | Use.SORT),
    planned_reason=text("Reason for the planned step", 255, uses=Use.PAGE),
)
