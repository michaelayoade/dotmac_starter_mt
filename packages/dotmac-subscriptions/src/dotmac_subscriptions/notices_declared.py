"""The announcements of subscriptions and what they say, for both compositions
with notices: a discount about to end, a prepaid service about to stop, a price
that changes, a service set to end. Money flows is not loaded here, and Template
Studio's names come from `stop_warnings`, where the announcements meet it."""

from typing import Final

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.planes import ModulePlane

from dotmac_subscriptions.actions import on_end_change
from dotmac_subscriptions.charges import bind_bounce_warning
from dotmac_subscriptions.end_notices import (
    END_DROPPED,
    END_DROPPED_STAFF,
    END_PLANNED,
    END_PLANNED_STAFF,
    end_changed,
)
from dotmac_subscriptions.price_changes import bind_price_messages
from dotmac_subscriptions.price_notices import (
    Studio,
    bind_studio,
    heard,
    say,
)
from dotmac_subscriptions.stop_warnings import (
    DISCOUNT_ENDS,
    NOTICE_POINT,
    PREPAID_BOUNCED,
    PREPAID_ENDS,
    PREPAID_GIVEN_BACK,
    PREPAID_RENEWED,
    PREPAID_STOPPED,
    PREPAID_UNREACHED,
    UPGRADE_UNPAID,
    NoticeType,
    message_accepted_at,
    message_state,
    raise_notice,
    tell_bounced_stop,
    tell_upgrade_unpaid,
)
from dotmac_subscriptions.upgrade_back import bind_upgrade_warning

PRICE_CHANGE = NoticeType(
    may_opt_out=False,
    code="subscriptions.price_change",
    label="The price of your service changes",
    variables=("service", "old", "new", "day"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={
        "service": "SVC-000001",
        "old": "NGN 10,000",
        "new": "NGN 11,000",
        "day": "1 March 2027",
    },
)
PRICE_LOWER = NoticeType(
    code="subscriptions.price_lower",
    label="The price of your service goes down",
    variables=("service", "old", "new", "day"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={
        "service": "SVC-000001",
        "old": "NGN 11,000",
        "new": "NGN 10,000",
        "day": "1 March 2027",
    },
)
PRICE_CHANGE_OFF = NoticeType(
    code="subscriptions.price_change_withdrawn",
    label="The price of your service stays",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "SVC-000001"},
)

#: What is sent while the organisation has written no text of its own.
_TEXTS = (
    MessageText(
        PREPAID_ENDS.code,
        "Add {amount} to keep your service running",
        "Your service: {service}. To go on, add {amount} to your account by {ends_on}.",
    ),
    MessageText(
        PREPAID_STOPPED.code,
        "Add {amount} to go on",
        "To go on, add {amount} to your account. Waiting: {service}. "
        "Renewed: {running}.",
    ),
    MessageText(
        PREPAID_RENEWED.code,
        "Your service has renewed",
        "Renewed: {service}.",
    ),
    MessageText(
        PREPAID_GIVEN_BACK.code,
        "What you paid ahead for {service} is unused money again",
        "What you set aside for the next period of {service} is unused money on "
        "your account again: {reason}. The service is paid until {paid_until}.",
    ),
    MessageText(
        PREPAID_BOUNCED.code,
        "Your payment did not go through: {service} stops on {stops_on}",
        "A payment for your service {service} did not go through, so it is not "
        "paid for. Add money before {stops_on} to keep it running; it stops no "
        "earlier than that.",
    ),
    MessageText(
        UPGRADE_UNPAID.code,
        "Your change to {plan} is not paid",
        "A payment for your change to {plan} on {service} did not go through. "
        "Without payment by {back_on} you go back to {old_plan}. You owe nothing "
        "for it then, and what was paid of it for the days after that returns "
        "to your account. A change already agreed for a later day begins on "
        "its day. You can choose {plan} again.",
    ),
    MessageText(
        PREPAID_UNREACHED.code,
        "Not reached: a payment for {service} did not go through",
        "The customer of service {service} has not been told that it will stop. "
        "Open the service and decide.",
    ),
    MessageText(
        DISCOUNT_ENDS.code,
        "The price of your service {service} changes after {ends_on}",
        "The discount on your service {service} ends on {ends_on}. From then "
        "its price is {price} for each period, before tax.",
    ),
    MessageText(
        PRICE_CHANGE.code,
        "The price of your service {service} changes",
        "The price of your service {service} changes from {old} to {new} for "
        "each period, from your first period starting on or after {day}.",
    ),
    MessageText(
        PRICE_LOWER.code,
        "The price of your service {service} goes down",
        "Good news: the price of your service {service} goes down from {old} to "
        "{new} for each period, from your first period starting on or after "
        "{day}. You need do nothing.",
    ),
    MessageText(
        PRICE_CHANGE_OFF.code,
        "The price of your service {service} stays",
        "The new price we told you about for your service {service} does not "
        "come: your price stays as it is.",
    ),
    MessageText(
        END_PLANNED.code,
        "{service} ends on {last_day}",
        "The last day of your service {service} is {last_day}. {device} Your last "
        "bill follows. If you change your mind, tell us before that day.",
    ),
    MessageText(
        END_DROPPED.code,
        "{service} carries on",
        "Your service {service} is no longer set to end: it carries on as before.",
    ),
    MessageText(
        END_PLANNED_STAFF.code,
        "{service} is to end on {last_day}",
        "The service {service} is set to end. Its last day is {last_day}.",
    ),
    MessageText(
        END_DROPPED_STAFF.code,
        "{service} is no longer to end",
        "The end set for the service {service} is off.",
    ),
)

on_end_change(end_changed)
bind_bounce_warning(tell_bounced_stop)
bind_upgrade_warning(tell_upgrade_unpaid)
bind_studio(
    Studio(
        raise_notice,
        message_state,
        message_accepted_at,
        PRICE_CHANGE,
        PRICE_LOWER,
        PRICE_CHANGE_OFF,
    )
)
bind_price_messages(say, heard)

NOTICE_CONTRIBUTIONS: Final = (
    Contribution(NOTICE_POINT, PREPAID_ENDS),
    Contribution(NOTICE_POINT, PREPAID_STOPPED),
    Contribution(NOTICE_POINT, PREPAID_RENEWED),
    Contribution(NOTICE_POINT, PREPAID_GIVEN_BACK),
    Contribution(NOTICE_POINT, PREPAID_BOUNCED),
    Contribution(NOTICE_POINT, PREPAID_UNREACHED),
    Contribution(NOTICE_POINT, UPGRADE_UNPAID),
    Contribution(NOTICE_POINT, DISCOUNT_ENDS),
    Contribution(NOTICE_POINT, PRICE_CHANGE),
    Contribution(NOTICE_POINT, PRICE_CHANGE_OFF),
    Contribution(NOTICE_POINT, PRICE_LOWER),
    Contribution(NOTICE_POINT, END_PLANNED),
    Contribution(NOTICE_POINT, END_DROPPED),
    Contribution(NOTICE_POINT, END_PLANNED_STAFF),
    Contribution(NOTICE_POINT, END_DROPPED_STAFF),
    *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
)

TELL_JOBS: Final = (
    JobSpec(
        code="tell_prepaid_after",
        handler="dotmac_subscriptions.stop_warnings:tell_prepaid_after",
        plane=ModulePlane.TENANT,
        interval_seconds=3600,
        mode="own_session",
        description="After a prepaid renewal day: renewed, or needs money.",
    ),
    JobSpec(
        code="warn_discount_end",
        handler="dotmac_subscriptions.stop_warnings:warn_discount_end",
        plane=ModulePlane.TENANT,
        interval_seconds=3600,
        mode="own_session",
        description="Announce the ordinary price before a discount ends.",
    ),
)
