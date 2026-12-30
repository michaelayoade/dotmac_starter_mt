"""What other modules announce that changes a service. Each handler reads the
references in the event only, and is safe to run again."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.module_absence import away
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import (
    CauseKind,
    CauseSource,
    Conflict,
    ServiceStatus,
)
from dotmac_services.models import ServiceCause, ServiceInstance
from dotmac_services.running import (
    charged_elsewhere,
    create_from_subscription,
    device_changed,
    follow_subscription,
    get_service,
    installed,
    lift_cause,
    raise_cause,
    refresh_addresses,
)

_LOG = logging.getLogger(__name__)
_ACTOR = "event"
_ACCOUNT = "billing-account:"


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _running(db: Session, tenant_id: UUID, *where: Any) -> list[ServiceInstance]:
    return list(
        db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
                *where,
            )
        )
    )


def subscription_status(event: Any, db: Any) -> None:
    """A subscription's status or causes changed: its service follows."""
    subscription_id = _uuid(event.payload.get("contract_id"))
    if subscription_id is None:
        return
    follow_subscription(
        db,
        tenant_id=event.tenant_id,
        subscription_id=subscription_id,
        actor_ref=_ACTOR,
        now=datetime.now(UTC),
    )


def device_swapped(event: Any, db: Any) -> None:
    """The customer's device was replaced: the service shows the new one and
    the old one is seen to."""
    _device(
        event,
        db,
        str(event.payload.get("old_serial_number") or ""),
        str(event.payload.get("new_serial_number") or "") or None,
    )


def device_given(event: Any, db: Any) -> None:
    """A first device was given to the service: it shows it from now."""
    serial = str(event.payload.get("serial_number") or "")
    service_id = _uuid(event.payload.get("service_ref"))
    if service_id is None or not serial:
        return
    device_changed(
        db,
        event.tenant_id,
        service_id,
        old="",
        new=serial,
        actor_ref=_ACTOR,
        now=datetime.now(UTC),
    )


def device_taken_off(event: Any, db: Any) -> None:
    _device(event, db, str(event.payload.get("serial_number") or ""), None)


def _device(event: Any, db: Any, old: str, new: str | None) -> None:
    service_id = _uuid(event.payload.get("service_ref"))
    if service_id is None or not old:
        return
    row = device_changed(
        db,
        event.tenant_id,
        service_id,
        old=old,
        new=new,
        actor_ref=_ACTOR,
        now=datetime.now(UTC),
    )
    # an ended service's device is fetched by what its end started
    if row is not None and row.status != ServiceStatus.TERMINATED:
        ports.device_off(db, row, old, new)


def project_installation_ready(event: Any, db: Any) -> None:
    """A project's marked step is done for a sold line: the service of that line
    is installed."""
    line_id = _uuid(event.payload.get("order_line_id"))
    if line_id is None:
        return
    found = ports.service_of_line(db, event.tenant_id, line_id)
    if found is not None:
        _installed_ref(db, event.tenant_id, found)


def installation_ready(event: Any, db: Any) -> None:
    """``service_ref`` is the service, or the subscription that has none yet."""
    ref = _uuid(event.payload.get("service_ref"))
    if ref is not None:
        _installed_ref(db, event.tenant_id, ref)


def _installed_ref(
    db: Any, tenant_id: UUID, ref: UUID, finished: datetime | None = None
) -> None:
    found = _running(db, tenant_id, ServiceInstance.id == ref) or _running(
        db, tenant_id, ServiceInstance.subscription_id == ref
    )
    if not found:
        facts = ports.subscriptions().facts(db, tenant_id, ref)
        if facts is None:
            return  # an installation of something that is no service
        found = [create_from_subscription(db, tenant_id=tenant_id, facts=facts)]
    for row in found:
        installed(
            db,
            tenant_id=tenant_id,
            service_id=row.id,
            actor_ref=_ACTOR,
            now=datetime.now(UTC),
            finished=finished,
        )


class TwoAnswers(Conflict):
    """One version of a source, said both ways."""


def _access(
    db: Session,
    tenant_id: UUID,
    rows: list[ServiceInstance],
    *,
    source: CauseSource,
    source_ref: str,
    active: bool,
    version: int,
) -> None:
    """One source's say about money, kept as causes and nowhere else. A newer
    version wins, an older one changes nothing, and one version saying two
    things is refused. A cause carried over from the old inputs is lifted with
    the source's own."""
    now = datetime.now(UTC)
    refs = (source_ref, f"carried:{source.value}")
    # one order for everybody, so two says don't wait on each other
    for row in sorted(rows, key=lambda r: str(r.id)):
        # held before its causes are read: an older say can't pass a newer one
        get_service(db, tenant_id, row.id)
        of_source = (
            ServiceCause.tenant_id == tenant_id,
            ServiceCause.service_id == row.id,
            ServiceCause.source == source,
            ServiceCause.source_ref.in_(refs),
        )
        seen = db.scalar(
            select(func.max(ServiceCause.source_version)).where(*of_source)
        )
        held = db.scalars(
            select(ServiceCause).where(*of_source, ServiceCause.lifted_at.is_(None))
        ).all()
        order = ports.report_order()(seen, bool(held), version, active)
        if order in ("stale", "same"):
            continue
        if order == "conflict":
            raise TwoAnswers("two reports of one version say different things")
        for cause in held:
            cause.source_version = version
        if active and not held:
            raise_cause(
                db,
                tenant_id=tenant_id,
                service_id=row.id,
                kind=CauseKind.NOT_PAID,
                source=source,
                source_ref=source_ref,
                actor_ref=_ACTOR,
                now=now,
                source_version=version,
            )
        elif not active and held:
            for cause in held:
                lift_cause(
                    db,
                    tenant_id=tenant_id,
                    service_id=row.id,
                    source=source,
                    source_ref=cause.source_ref,
                    actor_ref=_ACTOR,
                    now=now,
                )
        elif not active and version:
            # nothing to lift, but an older "not paid" must still lose to this
            db.add(
                ServiceCause(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    service_id=row.id,
                    kind=CauseKind.NOT_PAID,
                    source=source,
                    source_ref=source_ref,
                    source_version=version,
                    raised_by=_ACTOR,
                    since=now,
                    lifted_at=now,
                    lifted_by=_ACTOR,
                )
            )
            db.flush()


def _under_hold(
    db: Session, tenant_id: UUID, account: UUID, ref: str
) -> ColumnElement[bool]:
    """The services a billing account's hold speaks of: those it pays, and those
    still stopped by it that were given another account since."""
    ids = ports.subscriptions().on_account(db, tenant_id, account)
    carried = select(ServiceCause.service_id).where(
        ServiceCause.tenant_id == tenant_id,
        ServiceCause.source == CauseSource.COLLECTIONS,
        ServiceCause.source_ref == ref,
        ServiceCause.lifted_at.is_(None),
    )
    return or_(
        ServiceInstance.subscription_id.in_(ids), ServiceInstance.id.in_(carried)
    )


def _charged_here(db: Any, tenant_id: UUID, rows: Any) -> list[Any]:
    """Without those charged elsewhere: such a service is left on when a hold of
    the account stops the others."""
    return [
        row for row in rows if not charged_elsewhere(db, tenant_id, row.subscription_id)
    ]


def collections_hold(event: Any, db: Any) -> None:
    """A hold of the billing account stops every service it pays. A service that
    already carries this hold keeps it when it is given another account: it is
    lifted when this account's debt ends."""
    said = event.payload
    subject = str(said.get("subject_ref", ""))
    account = (
        _uuid(subject.removeprefix(_ACCOUNT)) if subject.startswith(_ACCOUNT) else None
    )
    if account is None:
        return
    ref = f"hold:{subject}"[:160]
    under = _under_hold(db, event.tenant_id, account, ref)
    rows = _running(db, event.tenant_id, under)
    if bool(said.get("active")):
        rows = _charged_here(db, event.tenant_id, rows)
    _access(
        db,
        event.tenant_id,
        rows,
        source=CauseSource.COLLECTIONS,
        source_ref=ref,
        active=bool(said.get("active")),
        version=int(said.get("source_version") or 0),
    )


def catch_up_holds(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Holds said, or lifted, and not heard of. Followed by the listener's own
    road, so a service stops only where stops are on."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        said = [
            found
            for entry in active_contributions(ports.ACCOUNT_HOLDS_POINT)
            for found in entry.target.standing(db, tenant_id)  # type: ignore[attr-defined]
        ]
    failed = 0
    for subject, active, version in said:
        if not subject.startswith(_ACCOUNT):
            continue
        account = _uuid(subject.removeprefix(_ACCOUNT))
        if account is None:
            continue
        ref = f"hold:{subject}"[:160]
        with sessions.transaction() as db:
            under = _under_hold(db, tenant_id, account, ref)
            rows = _running(db, tenant_id, under)
            if active:
                rows = _charged_here(db, tenant_id, rows)
            services = [row.id for row in rows]
        for service_id in services:
            try:
                with sessions.transaction() as db:
                    _access(
                        db,
                        tenant_id,
                        _running(db, tenant_id, ServiceInstance.id == service_id),
                        source=CauseSource.COLLECTIONS,
                        source_ref=ref,
                        active=active,
                        version=version,
                    )
            except TwoAnswers:
                continue  # this version was answered otherwise since: it stays
            except Exception:
                _LOG.exception("a hold was not followed")
                failed += 1
    if failed:  # not finished: what waits stays waiting
        raise RuntimeError(f"{failed} holds could not be followed")
    return JobOutcome(counters={"looked_at": len(said)})


def prepaid_charge(event: Any, db: Any) -> None:
    """A subscription's prepaid charge is uncovered, or covered again. Money
    flows says it for the charge the subscription asked."""
    said = event.payload
    ref = _uuid(said.get("service_reference"))
    if ref is None or said.get("signal") != "PREPAID_DEPLETED":
        return
    if said.get("active"):
        facts = ports.subscriptions().facts(db, event.tenant_id, ref)
        if facts is None or facts.stops_shut:
            # unknown counts as shut; once the facts are there and stops are
            # open, the services run takes it up
            return
    rows = _running(db, event.tenant_id, ServiceInstance.subscription_id == ref)
    _access(
        db,
        event.tenant_id,
        rows,
        source=CauseSource.SUBSCRIPTIONS,
        source_ref="prepaid",
        active=bool(said.get("active")),
        version=int(said.get("source_version") or 0),
    )


def addresses_changed(event: Any, db: Any) -> None:
    """Addresses given, taken or moved where they are allocated. The holder is
    named in the event; what is no service of ours is passed over."""
    ref = str(event.payload.get("aggregate_ref") or "")
    data = event.payload.get("data") or {}
    holder = _uuid(ref.partition("subscription:")[2] or data.get("subscription_id"))
    if holder is None:
        return
    for row in _running(db, event.tenant_id, ServiceInstance.id == holder):
        # locked before asking, as the run does: an older answer is not written
        # over a newer one
        row = get_service(db, event.tenant_id, row.id)
        db.refresh(row)
        refresh_addresses(db, row, actor_ref=_ACTOR, now=datetime.now(UTC))


#: How far back the daily run looks; further where the module was off longer.
_LOOKS_BACK: Final = timedelta(days=45)


def catch_up_installations(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Finished installations that were not heard of."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        since = datetime.now(UTC) - _LOOKS_BACK
        if off_since := away(db, "services")[0]:
            since = min(since, datetime.fromisoformat(off_since))
        said = [
            found
            for entry in active_contributions(ports.INSTALLATIONS_POINT)
            for found in entry.target.ready(db, tenant_id, since)  # type: ignore[attr-defined]
        ]
        for entry in active_contributions(ports.PROJECT_INSTALLATIONS_POINT):
            for line, at in entry.target.ready(db, tenant_id, since):  # type: ignore[attr-defined]
                if service := ports.service_of_line(db, tenant_id, line):
                    said.append((service, at))
    failed = 0
    for text, at in said:
        ref = _uuid(text)
        if ref is None:
            continue
        try:
            with sessions.transaction() as db:
                _catch_up_one(db, tenant_id, ref, at)
        except Conflict:
            continue  # the subscription has ended: nothing to install
        except Exception:
            _LOG.exception("an installation was not caught up")
            failed += 1
    if failed:  # not finished: what waits stays waiting
        raise RuntimeError(f"{failed} installations could not be caught up")
    return JobOutcome(counters={"looked_at": len(said)})


def _catch_up_one(db: Any, tenant_id: UUID, ref: UUID, at: datetime) -> None:
    held = list(
        db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                or_(
                    ServiceInstance.id == ref,
                    ServiceInstance.subscription_id == ref,
                ),
            )
        )
    )
    running = [r for r in held if r.status != ServiceStatus.TERMINATED]
    if held and not running:
        return  # it ended: not made again
    if any(r.last_installed_at and r.last_installed_at >= at for r in running):
        return  # heard already
    _installed_ref(db, tenant_id, ref, at)


__all__ = [
    "addresses_changed",
    "collections_hold",
    "installation_ready",
    "prepaid_charge",
]
