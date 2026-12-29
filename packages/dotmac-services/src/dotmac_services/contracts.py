"""Service-lifecycle commands and states."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID


class ServicesError(Exception):
    """Base service-lifecycle refusal."""


class Conflict(ServicesError):
    """The requested lifecycle mutation is inadmissible."""


class ServiceStatus(enum.StrEnum):
    ORDERED = "ORDERED"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    SUSPENDED = "SUSPENDED"
    TERMINATED = "TERMINATED"


class Acceptance(enum.StrEnum):
    """Customer care's say on a new service, beside its status; empty: not
    asked."""

    WAITING = "waiting"
    ACCEPTED = "accepted"
    NEEDS_ATTENTION = "needs_attention"


class CauseKind(enum.StrEnum):
    """Why a service is not on. Several can hold at once."""

    NOT_PAID = "not_paid"
    ASKED = "asked"
    FAULT = "fault"
    BREACH = "breach"
    #: Held by staff. Says nothing about the customer.
    HOLD = "hold"
    LIMIT = "limit"
    END = "end"


class CauseSource(enum.StrEnum):
    """Who says it. A cause is lifted by the one who raised it."""

    SUBSCRIPTIONS = "subscriptions"
    COLLECTIONS = "collections"
    STAFF = "staff"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class SubscriptionFacts:
    """What this module reads of a subscription. The application binds how."""

    subscription_id: UUID
    customer_id: UUID
    status: str
    causes: frozenset[str]
    billing_account_id: UUID | None
    specification_ref: str
    label: str
    #: Never stopped by itself for money: a person is told instead.
    keeps_on: bool = False
    #: Money already says it is off for an unpaid prepaid charge: the version of
    #: that report. None: it says nothing of the sort.
    unpaid_version: int | None = None
    #: Unpaid and may be stopped now. False while stops for money are switched
    #: off or their notice runs; starting again never waits for it.
    may_stop: bool = True
    #: The number a login may be named by, and the kind of service a login is
    #: drafted for; "" where none is drafted (brought over with its own).
    number: str = ""
    login_kind: str = ""
    #: When it was ordered here; ``None``: brought from elsewhere.
    ordered_at: datetime | None = None
    #: The agreed last day of an ended subscription, where one was agreed.
    last_day: date | None = None
    #: Another customer's subscription took this one's place: the service is
    #: theirs now.
    replaced_by: UUID | None = None
    #: The subscription of another customer this one took the place of.
    takes_over: UUID | None = None
    #: A running service that was taken over, whose new subscription is not
    #: active and has no days left to run without that.
    held_until_active: bool = False
    #: Another system charges it: no stop of an account for money reaches it.
    charged_elsewhere: bool = False
    #: The plan names this subscription has had: a service still named by one
    #: of them follows ``label``.
    former_labels: frozenset[str] = frozenset()
    #: The charging side's code keeps every stop for non-payment back: none is
    #: made or warned of.
    stops_shut: bool = False


@dataclass(frozen=True, slots=True)
class CreateService:
    customer_reference: str
    specification_reference: str
    qualification_reference: str | None = None


@dataclass(frozen=True, slots=True)
class TransitionService:
    service_id: UUID
    to_status: ServiceStatus
    reason: str
    occurred_at: datetime


__all__ = [
    "CauseKind",
    "CauseSource",
    "Conflict",
    "CreateService",
    "ServiceStatus",
    "ServicesError",
    "SubscriptionFacts",
    "TransitionService",
]
