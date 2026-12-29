"""What happens to a service: made from a subscription and an installation,
causes raised and lifted, the status that follows, and telling the network.

Every function works in the caller's save."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import followers
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.module_choice import applied_off, was_on
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_services import acceptance, ports
from dotmac_services.contracts import (
    CauseKind,
    CauseSource,
    Conflict,
    ServiceStatus,
    SubscriptionFacts,
)
from dotmac_services.models import (
    ServiceCause,
    ServiceInstance,
    ServiceLifecycleEvent,
    ServiceOutage,
)
from dotmac_services.rules import (
    NOT_PAID_SOURCES,
    is_on,
    status_of,
    subscription_causes,
    told,
)
from dotmac_services.settings import (
    DEVICE_CHOICES,
    END_DEVICE,
    END_DEVICE_DAYS,
    HOLD_TEXT,
    OVERRIDE_MAX_DAYS,
    STOP_LIST_DAYS,
)

#: A status change, with references only; the network and notices hear it.
STATUS_EVENT = "services.service.status.v1"


def get_service(
    db: Session, tenant_id: UUID, service_id: UUID, *, lock: bool = True
) -> ServiceInstance:
    query = select(ServiceInstance).where(
        ServiceInstance.tenant_id == tenant_id, ServiceInstance.id == service_id
    )
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None:
        raise Conflict("service was not found")
    return row


def open_causes(db: Session, tenant_id: UUID, service_id: UUID) -> list[ServiceCause]:
    return list(
        db.scalars(
            select(ServiceCause)
            .where(
                ServiceCause.tenant_id == tenant_id,
                ServiceCause.service_id == service_id,
                ServiceCause.lifted_at.is_(None),
            )
            .order_by(ServiceCause.since)
        )
    )


def _aware(value: datetime, like: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=like.tzinfo)


def kept_on(db: Session, row: ServiceInstance) -> bool:
    """Whether money never stops this service by itself."""
    if row.subscription_id is None:
        return False
    facts = ports.subscriptions().facts(db, row.tenant_id, row.subscription_id)
    return facts is not None and facts.keeps_on


def standing_causes(db: Session, row: ServiceInstance) -> list[ServiceCause]:
    """The causes that may stop it; what money alone says of a service that is
    kept on is left out."""
    causes = open_causes(db, row.tenant_id, row.id)
    if not kept_on(db, row):
        return causes
    return [c for c in causes if c.kind != CauseKind.NOT_PAID]


#: ``told(db, row, cause)``: a person is told money would have stopped it.
_KEPT: list[Callable[[Session, ServiceInstance, ServiceCause], None]] = []


def bind_kept_on(
    told_of: Callable[[Session, ServiceInstance, ServiceCause], None],
) -> None:
    _KEPT[:] = [told_of]


#: ``(db, service, was, is)`` hears a change of status, after the network.
_OBSERVERS: list[
    Callable[[Session, ServiceInstance, ServiceStatus, ServiceStatus], None]
] = []


def on_status_changed(
    observer: Callable[[Session, ServiceInstance, ServiceStatus, ServiceStatus], None],
) -> None:
    if observer not in _OBSERVERS:
        _OBSERVERS.append(observer)


#: ``observer(db, row)``: another customer has it now.
_TAKEN_OVER: list[Callable[[Session, ServiceInstance], None]] = []


def on_taken_over(observer: Callable[[Session, ServiceInstance], None]) -> None:
    if observer not in _TAKEN_OVER:
        _TAKEN_OVER.append(observer)


#: ``observer(db, row, words)``: it is about to go to somebody else; ``row`` is
#: still the former customer's, and ``words`` are what else they should hear.
_HANDING: list[Callable[[Session, ServiceInstance, Sequence[str]], None]] = []


def on_handing_over(
    observer: Callable[[Session, ServiceInstance, Sequence[str]], None],
) -> None:
    if observer not in _HANDING:
        _HANDING.append(observer)


def say_handing_over(db: Session, row: ServiceInstance, words: Sequence[str]) -> None:
    for observer in _HANDING:
        observer(db, row, words)


#: Set while a service changes hands: what goes off or on in it is nobody's news.
_HANDING_OVER: Final = "services.handing_over"


def handing_over(db: Session, row: ServiceInstance) -> bool:
    return db.info.get(_HANDING_OVER) == row.id


#: ``observer(db, row)``: a service was just made from its subscription.
_CREATED: list[Callable[[Session, ServiceInstance], None]] = []


def on_created(observer: Callable[[Session, ServiceInstance], None]) -> None:
    if observer not in _CREATED:
        _CREATED.append(observer)


def serve_device(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    *,
    device_ref: str | None,
    taken: str,
    actor_ref: str,
    now: datetime,
) -> None:
    """The device keeper says which device the service is on now. With none
    given, only the one that was taken off is dropped."""
    row = db.get(ServiceInstance, service_id)
    if row is None or row.tenant_id != tenant_id:
        return
    held = normalize_serial(row.device_ref or "")
    if device_ref is None and held != normalize_serial(taken):
        return
    if normalize_serial(device_ref or "") == held:
        return
    row.device_ref = None if device_ref is None else normalize_serial(device_ref)
    row.network_on = None
    settle(db, row, actor_ref=actor_ref, now=now)


def device_changed(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    *,
    old: str,
    new: str | None,
    actor_ref: str,
    now: datetime,
) -> ServiceInstance | None:
    """A device was swapped or taken off, as announced: the service follows and
    its history names both. An announcement older than what the service says
    changes nothing. Safe to repeat: answers the service only the first time."""
    row = db.get(ServiceInstance, service_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    if not old:
        reason = f"Device {new} given"
    elif new:
        reason = f"Device {old} replaced by {new}"
    else:
        reason = f"Device {old} taken off"
    newest = db.scalar(  # only the last device line: a device may come back
        select(ServiceLifecycleEvent.reason)
        .where(
            ServiceLifecycleEvent.tenant_id == tenant_id,
            ServiceLifecycleEvent.service_id == service_id,
            ServiceLifecycleEvent.reason.startswith("Device "),
        )
        .order_by(
            ServiceLifecycleEvent.occurred_at.desc(),
            ServiceLifecycleEvent.created_at.desc(),
        )
        .limit(1)
    )
    held = normalize_serial(row.device_ref or "")
    if newest == reason:
        return None
    if held not in ("", normalize_serial(old), normalize_serial(new or "")):
        if not old:  # typed by hand earlier: said, and left for a person
            db.add(
                ServiceLifecycleEvent(
                    tenant_id=tenant_id,
                    service_id=service_id,
                    from_status=row.status,
                    to_status=row.status,
                    occurred_at=now,
                    reason=f"{reason}, but the service names {row.device_ref}"[:500],
                )
            )
            db.flush()
        return None
    db.add(
        ServiceLifecycleEvent(
            tenant_id=tenant_id,
            service_id=service_id,
            from_status=row.status,
            to_status=row.status,
            occurred_at=now,
            reason=reason,
        )
    )
    serve_device(
        db,
        tenant_id,
        service_id,
        device_ref=new,
        taken=old,
        actor_ref=actor_ref,
        now=now,
    )
    db.flush()
    return row


def settle(
    db: Session, row: ServiceInstance, *, actor_ref: str, now: datetime
) -> ServiceStatus:
    """The status the causes give. A change is kept with its moment and told
    to the network; an unchanged status changes nothing."""
    causes = standing_causes(db, row)
    if kept_on(db, row) and _KEPT:
        for cause in open_causes(db, row.tenant_id, row.id):
            if cause.kind == CauseKind.NOT_PAID:
                _KEPT[0](db, row, cause)  # once for a cause: the notice sees to it
    overridden = (
        row.override_until is not None and _aware(row.override_until, now) > now
    )
    wanted = status_of(
        started=row.activated_at is not None,
        ended=row.terminated_at is not None,
        open_causes=[c.kind for c in causes],
        overridden=overridden,
    )
    money_only = row.why_off == CauseKind.NOT_PAID.value
    row.why_off = ", ".join(sorted({c.kind.value for c in causes})) or None
    row.shown_why = (
        told(
            (c.kind for c in causes),
            str(
                resolve_value(
                    db, HOLD_TEXT.domain, HOLD_TEXT.key, tenant_id=row.tenant_id
                )
                or ""
            ),
        )[:255]
        or None
    )
    # an ended service holds no address
    held = ports.addresses()
    if wanted == ServiceStatus.TERMINATED != row.status and held is not None:
        held.release(db, row.tenant_id, row.id, "service ended")
        row.fixed_address = row.delegated_range = None
    was = row.status
    if wanted != row.status:
        db.add(
            ServiceLifecycleEvent(
                tenant_id=row.tenant_id,
                service_id=row.id,
                from_status=row.status,
                to_status=wanted,
                occurred_at=now,
                reason=row.why_off or ("override" if overridden else "cause gone"),
            )
        )
        row.status = wanted
        row.off_since = None if is_on(wanted) else now
        if wanted == ServiceStatus.TERMINATED:
            row.terminated_at = row.terminated_at or now
            row.end_device_ref = row.device_ref
            acceptance.ended(row)
        enqueue_event(
            db,
            tenant_id=row.tenant_id,
            event_type=STATUS_EVENT,
            payload={"service_id": str(row.id), "status": wanted.value},
        )
    db.flush()
    # off before and after, but the form of the switch-off differs: the page
    # that asks for payment is only for who is off for money and nothing else
    if (
        row.network_on is False
        and wanted != ServiceStatus.TERMINATED
        and money_only != (row.why_off == CauseKind.NOT_PAID.value)
    ):
        row.network_on = None
    tell_network(db, row, actor_ref=actor_ref, now=now)
    if wanted != was:
        if wanted == ServiceStatus.TERMINATED:
            for ended in followers(ports.LOGIN_ENDED):
                ended(db, row.tenant_id, (str(row.id),))
        for observer in (*_OBSERVERS, *followers("services.status_changed")):
            observer(db, row, was, wanted)
    return wanted


def out_device(row: ServiceInstance) -> str:
    """The device of ours on the service, or the one it ended with."""
    return row.device_ref or row.end_device_ref or ""


def device_return(db: Session, row: ServiceInstance) -> str:
    """How the device comes back: what staff said, else the setting. Empty
    where the service has no device. One that is not ours is kept, whatever
    was said."""
    if not out_device(row):
        return ""
    if ports.device_theirs(db, row, out_device(row)):
        return "keep"
    said = row.device_return or str(
        resolve_value(db, END_DEVICE.domain, END_DEVICE.key, tenant_id=row.tenant_id)
        or ""
    )
    said = said.strip()
    return said if said in DEVICE_CHOICES else "visit"


#: ``observer(db, row)``: an ended service's device is still out after the days
#: set. Each is told again every run and does its own thing once.
_OVERDUE: list[Callable[[Session, ServiceInstance], None]] = []


def on_device_overdue(observer: Callable[[Session, ServiceInstance], None]) -> None:
    if observer not in _OVERDUE:
        _OVERDUE.append(observer)


#: ``observer(db, row, serial)``: a device taken off a running service is
#: still not received after the days set.
_NOT_BACK: list[Callable[[Session, ServiceInstance, str, bool], None]] = []


def on_device_not_back(
    observer: Callable[[Session, ServiceInstance, str, bool], None],
) -> None:
    if observer not in _NOT_BACK:
        _NOT_BACK.append(observer)


def follow_devices_out(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Ended longer ago than the days set, with the device still recorded on it
    and not one the customer keeps. Nothing is charged."""
    days = int(
        resolve_value(
            db, END_DEVICE_DAYS.domain, END_DEVICE_DAYS.key, tenant_id=tenant_id
        )
        or END_DEVICE_DAYS.default
    )
    found = 0
    for row in db.scalars(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.status == ServiceStatus.TERMINATED,
            or_(
                ServiceInstance.device_ref.is_not(None),
                ServiceInstance.end_device_ref.is_not(None),
            ),
            ServiceInstance.terminated_at <= now - timedelta(days=days),
            # a month to catch up on; older ends and old records are not chased
            ServiceInstance.terminated_at > now - timedelta(days=days + 30),
        )
    ).all():
        if device_return(db, row) == "keep" or ports.device_fetched(db, row):
            continue
        found += 1
        for observer in (*_OVERDUE, *followers("services.device_overdue")):
            observer(db, row)
    # swapped or left behind: the service goes on, the old one is still ours
    for ref, serial, left in ports.taken_off(
        db, tenant_id, now - timedelta(days=days), now - timedelta(days=days + 30)
    ):
        try:
            service = db.get(ServiceInstance, UUID(ref))
        except ValueError:
            continue
        if service is None or service.tenant_id != tenant_id:
            continue
        said = service.device_return or str(
            resolve_value(db, END_DEVICE.domain, END_DEVICE.key, tenant_id=tenant_id)
            or ""
        )
        if said.strip() == "keep":
            continue
        found += 1
        for tell in _NOT_BACK:
            tell(db, service, serial, left)
    return found


def _checked_off(row: ServiceInstance) -> bool:
    """A person's "it is off" about this time off. An older note was about an
    earlier stop: it stays, and hides nothing that is due now."""
    noted, since = row.stopped_by_hand_at, row.off_since
    if noted is None:
        return False
    return since is None or _aware(noted, since) >= _aware(since, noted)


def tell_network(
    db: Session, row: ServiceInstance, *, actor_ref: str, now: datetime
) -> None:
    """Once per change of on or off; a refusal is kept and tried again by the
    run. ``network_on`` is what the network has confirmed, empty while a wish
    waits: so a payment before the switch-off was carried out is told too. A
    service that never started has nothing on the network."""
    road = ports.network()
    if road is None or row.activated_at is None:
        return
    wanted = is_on(row.status)
    if silent := road.hold(db, row.tenant_id, row.id, on=wanted):
        # nothing is queued and nothing counts as told: once it is told again,
        # every service gets its state of that day. An end already confirmed
        # stays so.
        if row.status != ServiceStatus.TERMINATED or row.network_on is not False:
            row.network_on = None
            row.network_problem = silent[:255]
        _lists(db, road, row, wanted=wanted, now=now)
        db.flush()
        return
    # it is told again: what a person stopped is remembered until it is put back,
    # and stands on that list while it should be on. Put back: that check of
    # "it is off" is over and says nothing about a later stop.
    if row.put_back_done_at is not None:
        row.stopped_by_hand_at = row.stopped_by_hand_by = None
    if row.status == ServiceStatus.TERMINATED and (
        # a former holder's line alone holds back no stop
        (row.stop_due and (not row.stop_why or row.network_on is None))
        or (_checked_off(row) and row.network_on is not True)
    ):
        # listed while nothing was told (sent when a person says so), or a
        # person has checked that it is off
        return
    asked = getattr(road, "session_by_hand", None)
    # a session nothing here can end stands on "To stop by hand" until checked
    by_hand = not wanted and asked is not None and asked(db, row.tenant_id, row.id)
    row.put_back_due = wanted and row.stopped_by_hand_at is not None
    row.put_back_done_at, row.stop_old = None, False
    row.stop_due = bool(row.stop_why)
    if by_hand:
        row.stop_due = bool(row.stop_why) or not _checked_off(row)
    if row.network_on is wanted:
        db.flush()
        return
    problem = road.want(
        db, row.tenant_id, row.id, on=wanted, actor_ref=actor_ref, now=now
    )
    if problem:
        row.network_on = None
        row.network_problem = problem[:255]
    else:
        row.network_on = wanted
        row.network_problem = None
    # asked again now that the wish of this run is said
    if not wanted and asked is not None and asked(db, row.tenant_id, row.id):
        row.stop_due = bool(row.stop_why) or not _checked_off(row)
    db.flush()


def _lists(
    db: Session, road: Any, row: ServiceInstance, *, wanted: bool, now: datetime
) -> None:
    """While nothing is told, what a person has to do at the equipment."""
    by_us = road.stopped(db, row.tenant_id, row.id)
    if wanted:
        due = by_us or row.stopped_by_hand_at is not None
        if not due:
            row.put_back_done_at = None  # stopped again later: listed again
        elif row.put_back_done_at is not None and road.seen_off_since(
            db, row.tenant_id, row.id, row.put_back_done_at
        ):
            row.put_back_done_at = None  # the look after the press found it off
        row.put_back_due = due and row.put_back_done_at is None
        row.stop_due, row.stop_old = bool(row.stop_why), False
        return
    # a person put it back and it is off again: it has to be stopped again
    again = row.put_back_done_at is not None
    if again:
        row.put_back_done_at = None
        row.stopped_by_hand_at = row.stopped_by_hand_by = None
    row.put_back_due = False
    row.stop_due = bool(row.stop_why) or (
        not _checked_off(row) and (again or bool(row.stop_due) or not by_us)
    )
    days = resolve_value(
        db, STOP_LIST_DAYS.domain, STOP_LIST_DAYS.key, tenant_id=row.tenant_id
    )
    row.stop_old = bool(
        row.stop_due
        and row.terminated_at is not None
        and _aware(row.terminated_at, now) < now - timedelta(days=int(days))
    )


def stopped_by_hand(
    db: Session, *, tenant_id: UUID, service_id: UUID, actor_ref: str, now: datetime
) -> None:
    """A person checked at the equipment that it is off."""
    row = get_service(db, tenant_id, service_id)
    if not row.stop_due:
        raise Conflict("nothing of it waits to be stopped")
    if row.stop_why:
        # the former holder's connection only: the service itself is not off
        row.stop_why = None
        if is_on(row.status):
            row.stop_due, row.stop_old = False, False
        db.flush()
        return
    row.stop_due, row.stop_old = False, False
    row.stopped_by_hand_at, row.stopped_by_hand_by = now, actor_ref[:160]
    db.flush()


def send_listed_stop(
    db: Session, *, tenant_id: UUID, service_id: UUID, actor_ref: str, now: datetime
) -> None:
    """A person sends the stop of an ended service that was listed while the
    network wasn't told."""
    row = get_service(db, tenant_id, service_id)
    if not row.stop_due or row.status != ServiceStatus.TERMINATED:
        raise Conflict("nothing of it waits to be stopped")
    road = ports.network()
    if road is None or road.hold(db, tenant_id, UUID(int=0), on=False):
        raise Conflict("the network isn't told")
    row.stop_due, row.stop_old = False, False
    tell_network(db, row, actor_ref=actor_ref, now=now)
    db.flush()


def not_stopped_yet(db: Session, *, tenant_id: UUID, service_id: UUID) -> None:
    """The stop was noted by mistake."""
    row = get_service(db, tenant_id, service_id)
    if row.stopped_by_hand_at is None or is_on(row.status):
        raise Conflict("no stop of it is noted")
    row.stop_due = True
    row.stopped_by_hand_at = row.stopped_by_hand_by = None
    db.flush()


def not_put_back_yet(db: Session, *, tenant_id: UUID, service_id: UUID) -> None:
    """The putting back was noted by mistake."""
    row = get_service(db, tenant_id, service_id)
    if row.put_back_done_at is None or not is_on(row.status):
        raise Conflict("nothing of it is noted as put back")
    row.put_back_due, row.put_back_done_at = True, None
    db.flush()


def put_back_by_hand(
    db: Session, *, tenant_id: UUID, service_id: UUID, now: datetime
) -> None:
    """A person put it back at the equipment."""
    row = get_service(db, tenant_id, service_id)
    if not row.put_back_due:
        raise Conflict("nothing of it waits to be put back")
    row.put_back_due, row.put_back_done_at = False, now
    db.flush()


def login_changed(db: Session, tenant_id: UUID, service_ref: str) -> None:
    """A login was made, switched or given a new password."""
    try:
        service_id = UUID(service_ref)
    except ValueError:
        return
    replan(db, tenant_id, service_id, actor_ref="login-change", now=datetime.now(UTC))


def replan(
    db: Session, tenant_id: UUID, service_id: UUID, *, actor_ref: str, now: datetime
) -> None:
    """Tell the network again although on or off has not changed: a login was
    made or got a new password."""
    row = db.get(ServiceInstance, service_id)
    if row is None or row.tenant_id != tenant_id:
        return
    row.network_on = None
    tell_network(db, row, actor_ref=actor_ref, now=now)
    db.flush()


def refresh_addresses(
    db: Session, row: ServiceInstance, *, actor_ref: str, now: datetime
) -> None:
    """Copy what the service holds; a change is told to the network at once."""
    held = ports.addresses()
    if held is None or row.status == ServiceStatus.TERMINATED:
        return
    address, prefix = held.of_service(db, row.tenant_id, row.id)
    if (address, prefix) == (row.fixed_address, row.delegated_range):
        return
    row.fixed_address, row.delegated_range = address, prefix
    replan(db, row.tenant_id, row.id, actor_ref=actor_ref, now=now)


def moved(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    *,
    address_id: UUID,
    was_device: str | None = None,
    was_vlan: int | None = None,
    old_device: str | None = None,
    served_from: str | None = None,
    actor_ref: str,
    now: datetime,
) -> None:
    """The service is installed somewhere else now. ``was_device`` and
    ``was_vlan`` are what it had when the move was agreed: a device recorded
    since stays; the old one is cleared unless the visit said it was taken
    along, and one said to be left behind is taken off the service. Already
    recorded there, nothing is touched."""
    row = get_service(db, tenant_id, service_id)
    if row.address_id == address_id:
        return
    if old_device != "taken_along":
        if was_device and old_device in ("left", "lost", "kept_by_customer"):
            # while the service still says the old address: only one left
            # there is fetched
            ports.left_behind(
                db,
                row.tenant_id,
                row.id,
                was_device,
                actor_ref,
                fetch=old_device == "left",
            )
        if normalize_serial(row.device_ref or "") == normalize_serial(was_device or ""):
            row.device_ref = None
        if row.vlan == was_vlan:
            row.vlan = None
    row.address_id = address_id
    row.served_from_ref = served_from
    row.network_on = None
    settle(db, row, actor_ref=actor_ref, now=now)


def raise_cause(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    kind: CauseKind,
    source: CauseSource,
    source_ref: str,
    actor_ref: str,
    now: datetime,
    planned_end: datetime | None = None,
    note: str | None = None,
    source_version: int | None = None,
) -> ServiceStatus:
    """Add a cause, once: the same source and reference again changes only the
    planned end."""
    if kind == CauseKind.NOT_PAID and source not in NOT_PAID_SOURCES:
        raise Conflict("only subscriptions and collections say a service is not paid")
    if planned_end is not None and planned_end <= now:
        raise Conflict("the planned end is in the past")
    if planned_end is not None and kind in (CauseKind.NOT_PAID, CauseKind.END):
        raise Conflict("this cause has no planned end")
    row = get_service(db, tenant_id, service_id)
    if row.status == ServiceStatus.TERMINATED:
        return row.status
    held = db.scalar(
        select(ServiceCause).where(
            ServiceCause.tenant_id == tenant_id,
            ServiceCause.service_id == service_id,
            ServiceCause.source == source,
            ServiceCause.source_ref == source_ref,
            ServiceCause.lifted_at.is_(None),
        )
    )
    if held is None:
        db.add(
            ServiceCause(
                id=uuid4(),
                tenant_id=tenant_id,
                service_id=service_id,
                kind=kind,
                source=source,
                source_ref=source_ref,
                source_version=source_version,
                raised_by=actor_ref,
                since=now,
                planned_end=planned_end,
                note=note,
            )
        )
    else:
        held.planned_end = planned_end or held.planned_end
        held.source_version = source_version or held.source_version
    db.flush()
    return settle(db, row, actor_ref=actor_ref, now=now)


def lift_cause(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    source: CauseSource,
    source_ref: str,
    actor_ref: str,
    now: datetime,
) -> ServiceStatus:
    """Its source takes a cause back. The service is on only when none is left."""
    row = get_service(db, tenant_id, service_id)
    for held in open_causes(db, tenant_id, service_id):
        if held.source == source and held.source_ref == source_ref:
            held.lifted_at = now
            held.lifted_by = actor_ref
    db.flush()
    return settle(db, row, actor_ref=actor_ref, now=now)


def override(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    until: datetime,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> ServiceStatus:
    """Keep a service on over an unpaid bill or a limit: a reason and an end."""
    days = int(
        str(
            resolve_value(
                db,
                OVERRIDE_MAX_DAYS.domain,
                OVERRIDE_MAX_DAYS.key,
                tenant_id=tenant_id,
            )
        )
    )
    if not reason.strip():
        raise Conflict("say why")
    if not now < until <= now + timedelta(days=days):
        raise Conflict(f"an override ends within {days} day(s)")
    row = get_service(db, tenant_id, service_id)
    row.override_until = until
    row.override_reason = reason.strip()[:255]
    row.override_by = actor_ref
    return settle(db, row, actor_ref=actor_ref, now=now)


def end_override(
    db: Session, *, tenant_id: UUID, service_id: UUID, actor_ref: str, now: datetime
) -> ServiceStatus:
    row = get_service(db, tenant_id, service_id)
    row.override_until = now
    return settle(db, row, actor_ref=actor_ref, now=now)


def charged_elsewhere(
    db: Session, tenant_id: UUID, subscription_id: UUID | None
) -> bool:
    """Whether another system charges the service's subscription: then it is
    never off for money here, its own or its account's."""
    if subscription_id is None or not ports.subscribed():
        return False
    facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
    return getattr(facts, "charged_elsewhere", False) is True


def follow_account_hold(
    db: Session,
    row: ServiceInstance,
    billing_account_id: UUID | None,
    *,
    actor_ref: str,
    now: datetime,
) -> None:
    """A service made on a stopped account, or moved to one, carries the
    account's stop, under the same reference: paying lifts it for all of them.
    Services already there when the stop was said have it from the event."""
    kept = ports.account_stop()
    if kept is None or billing_account_id is None:
        return
    version = kept.standing(db, row.tenant_id, billing_account_id, keep=True)
    if version is None:
        return
    ref = f"hold:billing-account:{billing_account_id}"
    seen = db.scalar(
        select(func.max(ServiceCause.source_version)).where(
            ServiceCause.tenant_id == row.tenant_id,
            ServiceCause.service_id == row.id,
            ServiceCause.source == CauseSource.COLLECTIONS,
            ServiceCause.source_ref == ref,
        )
    )
    if seen is not None and seen >= version:
        return  # said to this service already
    raise_cause(
        db,
        tenant_id=row.tenant_id,
        service_id=row.id,
        kind=CauseKind.NOT_PAID,
        source=CauseSource.COLLECTIONS,
        source_ref=ref,
        actor_ref=actor_ref,
        now=now,
        source_version=version,
    )


def lift_ended_holds(
    db: Session, row: ServiceInstance, *, actor_ref: str, now: datetime
) -> None:
    """A stop of an account that is not stopped any more is lifted, whichever
    account the service is on now: one read just before the payment was saved
    would otherwise stay."""
    kept = ports.account_stop()
    if kept is None:
        return
    prefix = "hold:billing-account:"
    theirs = charged_elsewhere(db, row.tenant_id, getattr(row, "subscription_id", None))
    for cause in open_causes(db, row.tenant_id, row.id):
        if cause.source != CauseSource.COLLECTIONS:
            continue
        if not cause.source_ref.startswith(prefix):
            continue
        account = UUID(cause.source_ref.removeprefix(prefix))
        # charged elsewhere now: lifted though the account is still stopped, and
        # said again if it comes to be charged here
        version = 0 if theirs else kept.ended(db, row.tenant_id, account)
        if version is None:
            continue
        cause.source_version = version  # an older "not paid" now loses to this
        lift_cause(
            db,
            tenant_id=row.tenant_id,
            service_id=row.id,
            source=cause.source,
            source_ref=cause.source_ref,
            actor_ref=actor_ref,
            now=now,
        )


def create_from_subscription(
    db: Session,
    *,
    tenant_id: UUID,
    facts: SubscriptionFacts,
    address_id: UUID | None = None,
) -> ServiceInstance:
    """The one running service of a subscription; asking again returns it."""
    held = db.scalar(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == facts.subscription_id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
    )
    if held is not None:
        return held
    if facts.takes_over is not None:
        moved = _take_over(
            db, tenant_id, facts, actor_ref="event", now=datetime.now(UTC)
        )
        if moved is not None:
            follow_subscription(
                db,
                tenant_id=tenant_id,
                subscription_id=facts.subscription_id,
                actor_ref="event",
                now=datetime.now(UTC),
            )
            return moved
    if subscription_causes(facts.status, facts.causes).get("ended"):
        raise Conflict("the subscription has ended")
    row = ServiceInstance(
        id=uuid4(),
        tenant_id=tenant_id,
        customer_reference=str(facts.customer_id),
        specification_reference=facts.specification_ref or "unspecified",
        customer_id=facts.customer_id,
        subscription_id=facts.subscription_id,
        label=facts.label[:160],
        address_id=address_id,
        status=ServiceStatus.ORDERED,
    )
    db.add(row)
    db.flush()
    if facts.unpaid_version is not None and facts.may_stop:
        # the charge began to wait before there was a service to tell
        raise_cause(
            db,
            tenant_id=tenant_id,
            service_id=row.id,
            kind=CauseKind.NOT_PAID,
            source=CauseSource.SUBSCRIPTIONS,
            source_ref="prepaid",
            actor_ref="event",
            now=datetime.now(UTC),
            source_version=facts.unpaid_version,
        )
    if getattr(facts, "charged_elsewhere", False) is not True:
        follow_account_hold(
            db, row, facts.billing_account_id, actor_ref="event", now=datetime.now(UTC)
        )
    _login_made(db, row, facts)
    _mark_missed_login(db, row, facts, datetime.now(UTC))
    for observer in (*_CREATED, *followers("services.created")):
        observer(db, row)
    return row


LOADED_RUNNING: Final = "Loaded as running when the company moved in"
_LOADED_PAUSED: Final = "as loaded: paused in the old system"


def create_running(
    db: Session,
    *,
    tenant_id: UUID,
    facts: SubscriptionFacts,
    since: datetime,
    now: datetime,
) -> ServiceInstance:
    """The record of a service that already ran when the company moved in; asked
    again it is the same row. Born as it stands: no notice, no event, no login,
    and nothing told to the network (``network_on`` stays empty, because the
    network has confirmed nothing)."""
    held = db.scalar(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == facts.subscription_id,
        )
    )
    if held is not None:
        return held
    causes = subscription_causes(facts.status, facts.causes)
    if CauseKind.END in causes.values():
        raise Conflict("the subscription has ended")
    status = status_of(
        started=True, ended=False, open_causes=causes.values(), overridden=False
    )
    row = ServiceInstance(
        id=uuid4(),
        tenant_id=tenant_id,
        customer_reference=str(facts.customer_id),
        specification_reference=facts.specification_ref or "unspecified",
        customer_id=facts.customer_id,
        subscription_id=facts.subscription_id,
        label=facts.label[:160],
        status=status,
        activated_at=since,
        installed_at=since,
    )
    if causes:
        hold = resolve_value(db, HOLD_TEXT.domain, HOLD_TEXT.key, tenant_id=tenant_id)
        row.why_off = ", ".join(sorted({kind.value for kind in causes.values()}))
        row.shown_why = told(causes.values(), str(hold or ""))[:255] or None
    if not is_on(status):
        # off in the old system already: neither on "To stop by hand", nor
        # forgotten when it is put back on
        row.off_since = row.stopped_by_hand_at = now
        row.stopped_by_hand_by = _LOADED_PAUSED
    db.add(row)
    db.flush()
    for ref, kind in causes.items():
        db.add(
            ServiceCause(
                id=uuid4(),
                tenant_id=tenant_id,
                service_id=row.id,
                kind=kind,
                source=CauseSource.SUBSCRIPTIONS,
                source_ref=ref,
                raised_by="run",
                since=now,
            )
        )
    db.add(
        ServiceLifecycleEvent(
            tenant_id=tenant_id,
            service_id=row.id,
            from_status=status,
            to_status=status,
            occurred_at=now,
            reason=LOADED_RUNNING,
        )
    )
    db.flush()
    return row


#: In a service's history: it was made while logins were switched off, so the
#: run makes its login once they are on. Never worded anew: it is looked up.
MADE_WITHOUT_LOGIN: Final = "Made while logins were switched off"


def _login_made(db: Session, row: ServiceInstance, facts: SubscriptionFacts) -> None:
    kept = ports.logins()
    if kept is None or not facts.login_kind:
        return
    former = db.scalars(
        select(ServiceInstance.id)
        .where(
            ServiceInstance.tenant_id == row.tenant_id,
            ServiceInstance.customer_id == facts.customer_id,
            ServiceInstance.status == ServiceStatus.TERMINATED,
        )
        .order_by(ServiceInstance.terminated_at.desc())
    )
    kept.made(
        db,
        row.tenant_id,
        service_ref=str(row.id),
        number=facts.number,
        kind=facts.login_kind,
        customer_id=facts.customer_id,
        former_refs=[str(found) for found in former],
    )


def _mark_missed_login(
    db: Session, row: ServiceInstance, facts: SubscriptionFacts, now: datetime
) -> None:
    """Only where logins were on once: a module never switched on missed none."""
    if (
        ports.logins() is not None
        or not facts.login_kind
        or "network_access" not in applied_off()
        or not was_on(db, "network_access")
    ):
        return
    db.add(
        ServiceLifecycleEvent(
            tenant_id=row.tenant_id,
            service_id=row.id,
            from_status=row.status,
            to_status=row.status,
            occurred_at=now,
            reason=MADE_WITHOUT_LOGIN,
        )
    )


def lacks_login(db: Session, row: ServiceInstance) -> bool:
    """Whether a login would be made for this service now."""
    kept = ports.logins()
    if (
        kept is None
        or row.subscription_id is None
        or row.status == ServiceStatus.TERMINATED
    ):
        return False
    facts = ports.subscriptions().facts(db, row.tenant_id, row.subscription_id)
    return bool(
        facts
        and facts.login_kind
        and kept.lacking(db, row.tenant_id, str(row.id), facts.login_kind)
    )


def make_login(db: Session, row: ServiceInstance) -> None:
    """A person's press, for a service of before the run makes them by itself."""
    if row.subscription_id is None or row.status == ServiceStatus.TERMINATED:
        return
    facts = ports.subscriptions().facts(db, row.tenant_id, row.subscription_id)
    if facts is not None:
        _login_made(db, row, facts)


def make_missing_login(db: Session, row: ServiceInstance) -> None:
    """A service made while whoever keeps logins was off has none: made now.
    Safe to repeat. One without that mark waits for a person: a made-up login
    would stand in the way of the real one being brought in."""
    if (
        ports.logins() is None
        or row.subscription_id is None
        or row.status == ServiceStatus.TERMINATED
    ):
        return
    missed = db.scalar(
        select(ServiceLifecycleEvent.id)
        .where(
            ServiceLifecycleEvent.tenant_id == row.tenant_id,
            ServiceLifecycleEvent.service_id == row.id,
            ServiceLifecycleEvent.reason == MADE_WITHOUT_LOGIN,
        )
        .limit(1)
    )
    if missed is not None:
        make_login(db, row)


def installed(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    actor_ref: str,
    now: datetime,
    finished: datetime | None = None,
) -> ServiceStatus:
    """``finished``: when the installation was done, where that is heard of
    later. A plan that starts when installed counts that day."""
    row = get_service(db, tenant_id, service_id)
    row.installed_at = row.installed_at or finished or now
    row.last_installed_at = finished or now
    return try_start(db, row, actor_ref=actor_ref, now=now)


def try_start(
    db: Session, row: ServiceInstance, *, actor_ref: str, now: datetime
) -> ServiceStatus:
    """Start a service whose installation is finished and whose subscription
    is active. Anything else waits."""
    if row.activated_at is not None or row.installed_at is None:
        return row.status
    if row.subscription_id is None:
        return row.status
    facts = ports.subscriptions().facts(db, row.tenant_id, row.subscription_id)
    if facts is None or facts.status != "active":
        return row.status
    row.activated_at = now
    acceptance.began(db, row, now)
    return settle(db, row, actor_ref=actor_ref, now=now)


#: Causes that are about the former customer's money and terms, not the line.
_THEIRS: Final = (CauseSource.SUBSCRIPTIONS, CauseSource.COLLECTIONS)


def _take_over(
    db: Session,
    tenant_id: UUID,
    facts: SubscriptionFacts,
    *,
    actor_ref: str,
    now: datetime,
) -> ServiceInstance | None:
    """The same service goes to the customer whose subscription takes over:
    its login, addresses and device stay. What the former customer's money
    said about it is lifted and kept as history; their bills are not touched.
    None: there is no running service to hand over."""
    row = db.scalar(
        select(ServiceInstance)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == facts.takes_over,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
        .with_for_update()
    )
    if row is None or row.customer_id == facts.customer_id:
        return None
    former = db.scalars(
        select(ServiceCause).where(
            ServiceCause.tenant_id == tenant_id,
            ServiceCause.service_id == row.id,
            ServiceCause.source.in_(_THEIRS),
        )
    ).all()
    for cause in former:
        if cause.source_ref.startswith("before:"):
            continue
        if cause.lifted_at is None:
            cause.lifted_at = now
            cause.lifted_by = actor_ref
        # renamed, so that the new customer's reports are counted from their
        # own first one and not refused as older than the former's
        cause.source_ref = f"before:{str(facts.takes_over)[:8]}:{cause.source_ref}"[
            :160
        ]
    # an outage still open was theirs until now; it is not shown to the next one
    # as if they had been hit since it began
    for hit in db.scalars(
        select(ServiceOutage).where(
            ServiceOutage.tenant_id == tenant_id,
            ServiceOutage.service_id == row.id,
            ServiceOutage.ended_at.is_(None),
        )
    ).all():
        hit.ended_at = now
    row.override_until = row.override_reason = None
    row.subscription_id = facts.subscription_id
    row.specification_reference = facts.specification_ref or "unspecified"
    row.label = facts.label[:160]
    # who had it is kept, and its login gets a new password, at this flush
    row.customer_id = facts.customer_id
    row.customer_reference = str(facts.customer_id)
    db.flush()
    db.info[_HANDING_OVER] = row.id
    try:
        settle(db, row, actor_ref=actor_ref, now=now)
    finally:
        db.info.pop(_HANDING_OVER, None)
    # the new password, whether or not it is on or off has changed
    replan(db, tenant_id, row.id, actor_ref=actor_ref, now=now)
    _former_connection(db, tenant_id, row)
    for observer in _TAKEN_OVER:
        observer(db, row)
    return row


#: Why a running service stands on "To stop by hand" after a take-over.
FORMER_HOLDER: Final = "went to another customer: end the old connection"


def _former_connection(db: Session, tenant_id: UUID, row: ServiceInstance) -> None:
    """The former customer may still be signed in. Where nothing here can end
    that (nothing is told, the server isn't sent to, nobody says who is signed
    in), a person is told to."""
    said: list[str] = []
    for ask in followers("services.former_connection"):
        ask(db, tenant_id, str(row.id), said)
    if not said:  # it has no login
        return
    road = ports.network()
    told = road is not None and not road.hold(db, tenant_id, UUID(int=0), on=False)
    if told and "by_hand" not in said:
        return
    row.stop_why, row.stop_due, row.stop_old = FORMER_HOLDER, True, False
    db.flush()


def _named(label: str, facts: SubscriptionFacts) -> str:
    """The subscription's name, where the service was named after one of its
    plans; a name given otherwise is kept."""
    return facts.label[:160] if label in facts.former_labels else label


def current_name(db: Session, row: ServiceInstance) -> str:
    """What the service is called now, before the change is followed."""
    if row.subscription_id is None:
        return row.label
    try:
        source = ports.subscriptions()
    except Conflict:  # none are kept here
        return row.label
    facts = source.facts(db, row.tenant_id, row.subscription_id)
    return row.label if facts is None else _named(row.label, facts)


def follow_name(db: Session, tenant_id: UUID, subscription_id: UUID) -> None:
    """The subscription's terms changed: its service is called by the new plan."""
    for row in db.scalars(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription_id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
    ).all():
        row.label = current_name(db, row)
    db.flush()


def follow_subscription(
    db: Session,
    *,
    tenant_id: UUID,
    subscription_id: UUID,
    actor_ref: str,
    now: datetime,
) -> None:
    """Make the causes of the subscription the same as what it says now."""
    facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
    if facts is None:
        return
    if facts.replaced_by is not None:
        new = ports.subscriptions().facts(db, tenant_id, facts.replaced_by)
        if new is not None and new.takes_over == subscription_id:
            if _take_over(db, tenant_id, new, actor_ref=actor_ref, now=now):
                subscription_id, facts = new.subscription_id, new
    services = db.scalars(
        select(ServiceInstance)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription_id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
        .with_for_update()
    ).all()
    for row in services:
        wanted = subscription_causes(facts.status, facts.causes)
        if facts.held_until_active and row.activated_at is not None:
            wanted["status:waiting"] = CauseKind.HOLD
        row.label = _named(row.label, facts)
        held = {
            c.source_ref: c
            for c in open_causes(db, tenant_id, row.id)
            if c.source == CauseSource.SUBSCRIPTIONS
            and c.source_ref.startswith(("code:", "status:", "ended"))
        }
        for ref, cause in held.items():
            if ref not in wanted:
                cause.lifted_at = now
                cause.lifted_by = actor_ref
        for ref, kind in wanted.items():
            if ref not in held:
                db.add(
                    ServiceCause(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        service_id=row.id,
                        kind=kind,
                        source=CauseSource.SUBSCRIPTIONS,
                        source_ref=ref,
                        raised_by=actor_ref,
                        since=now,
                    )
                )
        db.flush()
        try_start(db, row, actor_ref=actor_ref, now=now)
        settle(db, row, actor_ref=actor_ref, now=now)


__all__ = [
    "STATUS_EVENT",
    "create_from_subscription",
    "end_override",
    "follow_subscription",
    "get_service",
    "installed",
    "lift_cause",
    "open_causes",
    "override",
    "raise_cause",
    "settle",
    "tell_network",
    "try_start",
]
