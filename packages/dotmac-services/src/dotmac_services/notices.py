"""Services with its messages: to the customer when a service goes off and comes
back, and to staff when money is due and a service is kept on.

For an application that also composes the notices module: it gives its services
module through ``with_notices``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Follower, Partner, link_on
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    cannot_send,
    people_contacts,
    raise_notice,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import Conflict, ServiceStatus
from dotmac_services.models import (
    ServiceCause,
    ServiceInstance,
    ServiceLifecycleEvent,
)
from dotmac_services.running import (
    bind_kept_on,
    device_return,
    handing_over,
    on_device_not_back,
    on_device_overdue,
    on_handing_over,
    on_status_changed,
    on_taken_over,
    out_device,
)
from dotmac_services.settings import END_BRING_TEXT, END_VISIT_TEXT
from dotmac_services.stop_told_answer import will_be_stopped

#: money-flows' link that stops unpaid services
_STOPS_LINK = "money_flows_service_stops"

KEPT_ON = NoticeType(
    code="services.kept_on_unpaid",
    label="Unpaid service left running",
    variables=("service",),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "Service"},
)
_TEXT = MessageText(
    KEPT_ON.code,
    "Payment is due and {service} is left running",
    "Money is due for {service}. It is never stopped by itself for money: "
    "decide what to do.",
)


OFF = NoticeType(
    may_opt_out=False,
    code="services.off",
    # why it is off may be money: the customer and the contacts for bills
    contact_mark="money",
    label="Service switched off",
    variables=("service", "why"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service", "why": "Payment is due"},
)
#: What the contacts for tickets and visits hear: never why.
OFF_CONTACT = NoticeType(
    code="services.off_contact",
    label="Service switched off, to the contact for tickets",
    variables=("service",),
    audiences=("contact",),
    outside=("contact",),
    channels=("email",),
    sample={"service": "Service"},
)
_OFF_CONTACT_TEXT = MessageText(
    OFF_CONTACT.code,
    "{service} is switched off",
    "{service} is switched off. Ask the account holder, or get in touch with us.",
)
BACK = NoticeType(
    may_opt_out=False,
    code="services.back",
    contact_mark="tickets_visits",
    label="Service back on",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service"},
)
_OFF_TEXT = MessageText(
    OFF.code, "{service} is switched off", "{service} is switched off. {why}"
)
_BACK_TEXT = MessageText(
    BACK.code, "{service} is back on", "{service} is switched on again."
)
ENDED = NoticeType(
    may_opt_out=False,
    code="services.ended",
    contact_mark="tickets_visits",
    label="Your service has ended",
    variables=("service", "last_day", "device"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service", "last_day": "1 January 2027", "device": ""},
)
STILL_OUT = NoticeType(
    code="services.device_still_out",
    contact_mark="tickets_visits",
    label="Our device is still with you",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service"},
)
OUT_STAFF = NoticeType(
    code="services.device_to_fetch",
    label="A device has not come back",
    variables=("service", "device"),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "Service", "device": "Serial"},
)
_ENDED_TEXT = MessageText(
    ENDED.code,
    "{service} has ended",
    "{service} ended on {last_day}. {device} Your last bill follows. Money you "
    "paid ahead for days you did not use is credited to your account.",
)
_STILL_OUT_TEXT = MessageText(
    STILL_OUT.code,
    "Our device from {service} has not come back",
    "{service} has ended and we have not received our device. Please bring it "
    "to us or tell us when we may fetch it.",
)
_OUT_STAFF_TEXT = MessageText(
    OUT_STAFF.code,
    "A device has not come back",
    "{service} ended and {device} is still out. Follow it up from the visit.",
)


OLD_OUT = NoticeType(
    code="services.old_device_still_out",
    label="Our old device is still with you",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service"},
)
OLD_OUT_STAFF = NoticeType(
    code="services.old_device_to_fetch",
    label="A replaced device has not come back",
    variables=("service", "device"),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "Service", "device": "Serial"},
)
_OLD_OUT_TEXT = MessageText(
    OLD_OUT.code,
    "Our old device from {service} has not come back",
    "A device of ours was left with you at {service} and we have not "
    "received it. Please bring it to us or tell us when we may fetch it.",
)
_OLD_OUT_STAFF_TEXT = MessageText(
    OLD_OUT_STAFF.code,
    "A replaced device has not come back",
    "{device} was taken off {service} and has not been received.",
)


def _ended(db: Session, row: ServiceInstance) -> None:
    parties = ports.people_of(db, row.tenant_id, row.customer_id)
    if not parties or row.activated_at is None or row.terminated_at is None:
        return
    spec = {"visit": END_VISIT_TEXT, "brings": END_BRING_TEXT}.get(
        device_return(db, row)
    )
    said = (
        ""
        if spec is None
        else str(
            resolve_value(db, spec.domain, spec.key, tenant_id=row.tenant_id) or ""
        )
    )
    moment = row.terminated_at
    if moment.tzinfo is not None:
        moment = moment.astimezone(settings_display(db, row.tenant_id).timezone)
    agreed = None
    if row.subscription_id is not None:
        try:
            facts = ports.subscriptions().facts(db, row.tenant_id, row.subscription_id)
        except Conflict:
            # subscriptions are not set up: an end is never held up by its words
            facts = None
        agreed = None if facts is None else facts.last_day
    raise_notice(
        db,
        row.tenant_id,
        ENDED,
        key=f"{ENDED.code}:{row.id}",
        values={
            "service": row.label or "Service",
            # the run ends it after the agreed day: that day is what is said
            "last_day": agreed or company_day(db, row.tenant_id, moment),
            "device": said,
        },
        audiences={"customer": parties},
        about=("service", row.id),
    )


def _not_back(db: Session, row: ServiceInstance, serial: str, left: bool) -> None:
    """A device taken off a service that goes on. Said once per device. The
    customer is asked only for one left with them; one an installer holds is
    ours to follow."""
    service = row.label or "Service"
    parties = ports.people_of(db, row.tenant_id, row.customer_id) if left else []
    if parties:
        raise_notice(
            db,
            row.tenant_id,
            OLD_OUT,
            key=f"{OLD_OUT.code}:{row.id}:{serial}",
            values={"service": service},
            audiences={"customer": parties},
            about=("service", row.id),
        )
    raise_notice(
        db,
        row.tenant_id,
        OLD_OUT_STAFF,
        key=f"{OLD_OUT_STAFF.code}:{row.id}:{serial}",
        values={"service": service, "device": serial},
        roles=("admin",),
        about=("service", row.id),
    )


def _still_out(db: Session, row: ServiceInstance) -> None:
    """Said once; never a charge."""
    service = row.label or "Service"
    parties = ports.people_of(db, row.tenant_id, row.customer_id)
    if parties:
        raise_notice(
            db,
            row.tenant_id,
            STILL_OUT,
            key=f"{STILL_OUT.code}:{row.id}",
            values={"service": service},
            audiences={"customer": parties},
            about=("service", row.id),
        )
    raise_notice(
        db,
        row.tenant_id,
        OUT_STAFF,
        key=f"{OUT_STAFF.code}:{row.id}",
        values={"service": service, "device": out_device(row)},
        roles=("admin",),
        about=("service", row.id),
    )


READY = NoticeType(
    code="services.ready",
    contact_mark="tickets_visits",
    label="Your service is ready",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service"},
)
_READY_TEXT = MessageText(
    READY.code,
    "{service} is ready",
    "{service} is ready to use. Sign in to your account to see it and, where "
    "it has a login, to set its password.",
)


TAKEN_OVER = NoticeType(
    may_opt_out=False,
    code="services.taken_over",
    label="A service is being moved to you",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service"},
)
_TAKEN_OVER_TEXT = MessageText(
    TAKEN_OVER.code,
    "{service} will be yours",
    "{service} is being moved to you. Sign in to your account to see it. Where "
    "it has a login, set a new password: the old one no longer works.",
)
HANDED_ON = NoticeType(
    may_opt_out=False,
    code="services.handed_on",
    label="Your service went to another customer",
    variables=("service", "visit"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "Service", "visit": ""},
)
_HANDED_ON_TEXT = MessageText(
    HANDED_ON.code,
    "{service} has ended for you",
    "Another customer has taken over {service}. It has ended for you. {visit}",
)


def _say_hand(
    db: Session, row: ServiceInstance, notice: NoticeType, values: dict[str, str]
) -> None:
    parties = ports.people_of(db, row.tenant_id, row.customer_id)
    if parties:
        raise_notice(
            db,
            row.tenant_id,
            notice,
            key=f"{notice.code}:{row.id}:{row.subscription_id}",
            values={"service": row.label or "Service", **values},
            audiences={"customer": parties},
            about=("service", row.id),
        )


def _taken_over(db: Session, row: ServiceInstance) -> None:
    """To the new customer, who isn't told who had it."""
    _say_hand(db, row, TAKEN_OVER, {})


def _handing_over(db: Session, row: ServiceInstance, words: Sequence[str]) -> None:
    """To the former customer, once, with whatever was called off for it."""
    _say_hand(db, row, HANDED_ON, {"visit": " ".join(words)})


def _waited_for_new_holder(db: Session, row: ServiceInstance) -> ServiceCause | None:
    """The wait a take-over puts on a service until the new customer's
    subscription is active; no other waiting gives a cause."""
    return db.scalars(
        select(ServiceCause)
        .where(
            ServiceCause.tenant_id == row.tenant_id,
            ServiceCause.service_id == row.id,
            ServiceCause.source_ref == "status:waiting",
        )
        .order_by(ServiceCause.since.desc())
        .limit(1)
    ).first()


def _first_time_theirs(db: Session, row: ServiceInstance, wait: ServiceCause) -> bool:
    on = db.scalar(
        select(func.count()).where(
            ServiceLifecycleEvent.service_id == row.id,
            ServiceLifecycleEvent.to_status == ServiceStatus.ACTIVE,
            ServiceLifecycleEvent.occurred_at > wait.since,
        )
    )
    return on == 1


_OFF_STATUSES = (ServiceStatus.SUSPENDED, ServiceStatus.PAUSED)


def _status_said(
    db: Session,
    row: ServiceInstance,
    was: ServiceStatus,
    status: ServiceStatus,
) -> None:
    """Ready for the first time, off, back again and ended."""
    if status == ServiceStatus.TERMINATED and was != status:
        _ended(db, row)
        return
    if handing_over(db, row):
        return
    if was == ServiceStatus.ACTIVE and status in _OFF_STATUSES:
        notice = OFF
    elif was in _OFF_STATUSES and status == ServiceStatus.ACTIVE:
        notice = BACK
    elif was == ServiceStatus.ORDERED and status == ServiceStatus.ACTIVE:
        notice = READY
    else:
        return
    if notice is not READY:
        db.flush()
        wait = _waited_for_new_holder(db, row)
        if wait is not None:
            if notice is OFF and wait.lifted_at is None:
                return  # they were told it will be theirs, not that it is off
            if notice is BACK and _first_time_theirs(db, row, wait):
                notice = READY
    parties = ports.people_of(db, row.tenant_id, row.customer_id)
    if not parties:
        return
    values = {"service": row.label or "Service"}
    if notice is OFF:
        values["why"] = row.shown_why or ""
    db.flush()
    changes = db.scalar(
        select(func.count()).where(ServiceLifecycleEvent.service_id == row.id)
    )
    raise_notice(
        db,
        row.tenant_id,
        notice,
        key=f"{notice.code}:{row.id}:{changes}",
        values=values,
        audiences={"customer": parties},
        about=("service", row.id),
    )
    if notice is OFF:
        _tell_contacts_off(db, row, parties, f"{notice.code}:{row.id}:{changes}")


def _tell_contacts_off(
    db: Session, row: ServiceInstance, customers: list[UUID], key: str
) -> None:
    """The contacts for tickets and visits who are not told as bill contacts."""
    contacts = (
        people_contacts(db, row.tenant_id, customers, "tickets_visits")
        - people_contacts(db, row.tenant_id, customers, "money")
        - set(customers)
    )
    if contacts:
        raise_notice(
            db,
            row.tenant_id,
            OFF_CONTACT,
            key=f"{key}:contact",
            values={"service": row.label or "Service"},
            audiences={"contact": sorted(contacts)},
            about=("service", row.id),
        )


def _tell(db: Session, row: ServiceInstance, cause: ServiceCause) -> None:
    raise_notice(
        db,
        row.tenant_id,
        KEPT_ON,
        key=f"kept_on:{cause.id}",
        values={"service": row.label or str(row.id)},
        roles=("admin",),
        about=("service", row.id),
    )


class _StopMessageCanGo:
    """Charging is not switched on while customers couldn't be told that a
    service will be switched off."""

    about_stop_messages = True

    def why_not(self, db: Session, tenant_id: UUID) -> str | None:
        if not link_on(db, tenant_id, _STOPS_LINK):
            return None  # nothing stops, so there is nothing to warn of
        why = cannot_send(db, tenant_id, STOPS_ON)
        if why is None:
            return None
        return (
            f'Customers can\'t be sent "{STOPS_ON.label}": {why}. '
            "Set up its sender and text under Messages first."
        )


def _still_unpaid(db: Session, tenant_id: Any, key: str) -> str | None:
    """Why the notice is no longer true; None: send it."""
    row = db.get(ServiceInstance, UUID(key.split(":")[1]))
    if row is None or row.tenant_id != tenant_id or row.subscription_id is None:
        return "gone"
    facts = ports.subscriptions().facts(db, tenant_id, row.subscription_id)
    if facts is None or facts.unpaid_version is None:
        return "paid meanwhile"
    if not link_on(db, tenant_id, _STOPS_LINK):
        return "unpaid services aren't stopped"
    if facts.stops_shut:
        return "unpaid services aren't stopped"
    zone = settings_display(db, tenant_id).timezone
    if (
        date.fromisoformat(key.split(":")[2])
        <= datetime.now(UTC).astimezone(zone).date()
    ):
        # on the named day the run gives a new notice with a new day
        return "the stop day it names has passed"
    return None if will_be_stopped(db, row) else "not to be stopped"


STOPS_ON = NoticeType(
    may_opt_out=False,
    code="services.stops_on",
    contact_mark="money",
    label="Service will be switched off",
    variables=("service", "stops_on"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_still_unpaid,
    must_check=True,
    warns_of_stop=True,
    types={"stops_on": "date"},
    sample={"service": "Service", "stops_on": "2027-01-31"},
)
_STOPS_ON_TEXT = MessageText(
    STOPS_ON.code,
    "{service} will be switched off on {stops_on}",
    "There isn't enough money for {service}. It will be switched off on "
    "{stops_on} unless it is paid before.",
)


def _stop_planned(
    db: Session, tenant_id: Any, service_reference: str, stops_on: Any, now: Any
) -> None:
    """Money-flows' notice before a stop, to each service of the subscription."""
    try:
        subscription = UUID(service_reference)
    except ValueError:
        return
    for row in db.scalars(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription,
            ServiceInstance.status == ServiceStatus.ACTIVE,
        )
    ):
        if not will_be_stopped(db, row):
            continue
        # nobody to reach: the notices module lists it for staff
        parties = ports.people_of(db, tenant_id, row.customer_id)
        raise_notice(
            db,
            tenant_id,
            STOPS_ON,
            key=f"stops_on:{row.id}:{stops_on}",
            values={"service": row.label or "Service", "stops_on": stops_on},
            audiences={"customer": list(parties)},
            stops_on=stops_on,
            now=now,
            about=("service", row.id),
        )


STOPS_RESUMING = NoticeType(
    code="services.stops_resuming",
    label="Stops for unpaid services apply again",
    variables=("count", "since", "stops_on"),
    channels=("email",),
    types={"since": "date", "stops_on": "date"},
    sample={"count": "3", "since": "2027-01-01", "stops_on": "2027-01-31"},
)
_STOPS_RESUMING_TEXT = MessageText(
    STOPS_RESUMING.code,
    "Unpaid services stop from {stops_on}",
    "{count} services have waited for payment since {since}. Their customers "
    "are told now, and those still unpaid are switched off on {stops_on}.",
)


def _stops_resuming(
    db: Session,
    tenant_id: Any,
    count: int,
    since: Any,
    stops_on: Any,
    now: Any,
) -> None:
    raise_notice(
        db,
        tenant_id,
        STOPS_RESUMING,
        key=f"stops_resuming:{stops_on}",
        values={"count": str(count), "since": since, "stops_on": stops_on},
        roles=("admin",),
        now=now,
    )


def with_notices(module: Any) -> Any:
    bind_kept_on(_tell)
    on_status_changed(_status_said)
    on_taken_over(_taken_over)
    on_handing_over(_handing_over)
    on_device_overdue(_still_out)
    on_device_not_back(_not_back)
    return replace(
        module,
        tenant_dependencies=(*module.tenant_dependencies, "template_studio"),
        followers=(
            *module.followers,
            Follower("money_flows.stop_planned", _stop_planned),
            Follower("money_flows.stops_resuming", _stops_resuming),
        ),
        contributions=(
            *module.contributions,
            Contribution(NOTICE_POINT, KEPT_ON),
            Contribution(NOTICE_POINT, STOPS_ON),
            Contribution(
                "money_flows.charge_blockers",
                Partner(
                    "services.stop_message", _StopMessageCanGo(), part="prepaid stops"
                ),
            ),
            Contribution(NOTICE_POINT, STOPS_RESUMING),
            Contribution(MESSAGE_TEXTS_POINT, _STOPS_RESUMING_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _STOPS_ON_TEXT),
            Contribution(NOTICE_POINT, OFF),
            Contribution(NOTICE_POINT, BACK),
            Contribution(NOTICE_POINT, OFF_CONTACT),
            Contribution(MESSAGE_TEXTS_POINT, _OFF_CONTACT_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _OFF_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _BACK_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _TEXT),
            Contribution(NOTICE_POINT, TAKEN_OVER),
            Contribution(NOTICE_POINT, HANDED_ON),
            Contribution(MESSAGE_TEXTS_POINT, _TAKEN_OVER_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _HANDED_ON_TEXT),
            Contribution(NOTICE_POINT, READY),
            Contribution(MESSAGE_TEXTS_POINT, _READY_TEXT),
            Contribution(NOTICE_POINT, ENDED),
            Contribution(NOTICE_POINT, STILL_OUT),
            Contribution(NOTICE_POINT, OLD_OUT),
            Contribution(NOTICE_POINT, OLD_OUT_STAFF),
            Contribution(NOTICE_POINT, OUT_STAFF),
            Contribution(MESSAGE_TEXTS_POINT, _ENDED_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _STILL_OUT_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _OLD_OUT_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _OLD_OUT_STAFF_TEXT),
            Contribution(MESSAGE_TEXTS_POINT, _OUT_STAFF_TEXT),
        ),
    )


__all__ = ["BACK", "KEPT_ON", "OFF", "with_notices"]
