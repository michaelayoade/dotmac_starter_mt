"""The statuses of a subscription, why it is off, and where a price comes from."""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class SubscriptionStatus(StrEnum):
    waiting = "waiting"
    active = "active"
    blocked = "blocked"
    suspended = "suspended"
    paused = "paused"
    stopped = "stopped"
    disabled = "disabled"
    cancelled = "cancelled"
    expired = "expired"
    hidden = "hidden"
    archived = "archived"


class Cause(StrEnum):
    """Why a service is off. Several can hold at once."""

    invoice_overdue = "invoice_overdue"
    balance_low = "balance_low"
    limit_reached = "limit_reached"
    staff = "staff"
    holiday = "holiday"
    technical = "technical"
    billing_not_approved = "billing_not_approved"
    carried_over = "carried_over"


class PriceSource(StrEnum):
    plan_version = "plan_version"
    agreed = "agreed"
    carried_over = "carried_over"


class SoldTo(StrEnum):
    """Whom a plan is meant for."""

    any = "any"
    home = "home"
    business = "business"


class CoverageCheck(StrEnum):
    """Whether what a plan sells waits for a yes from coverage."""

    company_rule = "company_rule"
    needed = "needed"
    not_needed = "not_needed"


class NotCharged(StrEnum):
    """Why the run asked nothing for a service."""

    no_billing_account = "no_billing_account"
    no_account_terms = "no_account_terms"
    no_vat_category = "no_vat_category"
    period_too_old = "period_too_old"
    waiting_for_money = "waiting_for_money"
    #: Sold on an order whose money was taken back; not begun.
    waits_for_payment = "waits_for_payment"
    needs_a_look = "needs_a_look"
    waits_for_start = "waits_for_start"
    period_differs = "period_differs"
    #: Ended, and an earlier month needs a look before the last part is asked.
    last_part_held = "last_part_held"
    #: It becomes active when charged, and nothing is charged yet.
    charging_is_off = "charging_is_off"
    #: Something its start needs is not filled in: not started, not billed.
    something_missing = "something_missing"
    #: The one-time price is not paid: it cannot be installed.
    waits_for_installation_price = "install_price_unpaid"
    #: Another system charges this service; nothing is asked here.
    charged_elsewhere = "charged_elsewhere"
    #: Days after a handover that nobody charged: a person says ask or leave.
    days_unanswered = "days_unanswered"


#: A service that has ended for good.
ENDED: Final = ("cancelled", "expired", "hidden", "archived")
#: Invoiced after the service: a waiting one too, which then becomes active.
POSTPAID_CHARGED: Final = ("waiting", "active")
#: Prepaid renews.
PREPAID_CHARGED: Final = ("active", "blocked")
#: A charge that waits for money is still asked while the service is like this.
STILL_ASKED: Final = ("waiting", "active", "blocked", "suspended")


def causes_of(held: str | None) -> frozenset[str]:
    return frozenset((held or "").split())


def held_causes(codes: frozenset[str]) -> str | None:
    return " ".join(sorted(codes)) or None
