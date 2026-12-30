"""The scheduled run: planned ends that passed, overrides that ran out,
subscriptions that changed without telling, and the network.

One save per service; one service's fault stays its own."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.contributions import followers
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import and_, func, or_, select

from dotmac_services import ports
from dotmac_services.contracts import CauseKind, CauseSource, ServiceStatus
from dotmac_services.models import (
    ServiceCause,
    ServiceFormerHolder,
    ServiceInstance,
)
from dotmac_services.running import (
    create_from_subscription,
    create_running,
    follow_account_hold,
    follow_devices_out,
    follow_subscription,
    get_service,
    lift_cause,
    lift_ended_holds,
    make_missing_login,
    raise_cause,
    refresh_addresses,
    settle,
    tell_network,
    try_start,
)

_LOG = logging.getLogger(__name__)


def _served(db: Any, tenant_id: UUID) -> set[UUID]:
    """Subscriptions that have or had a service: an ended one is not remade."""
    return set(
        db.scalars(
            select(ServiceInstance.subscription_id).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.subscription_id.is_not(None),
            )
        )
    )


def _for_new_subscriptions(sessions: Any, tenant_id: UUID) -> list[str]:
    """A sold plan's subscription gets its service, waiting for installation,
    one save each. Answers why each one that failed was left."""
    if not ports.subscribed():
        return []
    with sessions.transaction() as db:
        needing = ports.subscriptions().without_service(db, tenant_id)
        had = _served(db, tenant_id) if needing else set()
    left: list[str] = []
    for subscription_id in needing:
        if subscription_id in had:
            continue
        try:
            with sessions.transaction() as db:
                facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
                if facts is not None:
                    create_from_subscription(db, tenant_id=tenant_id, facts=facts)
        except Exception as error:  # listed; taken again at the next run
            _LOG.warning("no service made for a subscription", exc_info=True)
            left.append(str(getattr(error, "code", type(error).__name__)))
    return left


def not_recorded(db: Any, tenant_id: UUID) -> list[tuple[UUID, datetime]]:
    """Loaded as running, and no service record yet."""
    loaded = ports.subscriptions().running_already(db, tenant_id)
    had = _served(db, tenant_id) if loaded else set()
    return [(found, since) for found, since in loaded if found not in had]


def _for_loaded(sessions: Any, tenant_id: UUID) -> tuple[int, list[str]]:
    """Services that ran when the company moved in get their record, one save
    each. Answers how many were made, and why each other one was left."""
    if not ports.subscribed():
        return 0, []
    with sessions.transaction() as db:
        missing = not_recorded(db, tenant_id)
    made, left = 0, []
    for subscription_id, since in missing:
        try:
            with sessions.transaction() as db:
                facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
                if facts is None:
                    left.append("no_customer")
                    continue
                create_running(
                    db,
                    tenant_id=tenant_id,
                    facts=facts,
                    since=since,
                    now=datetime.now(UTC),
                )
        except Exception as error:  # listed; the other services are done
            left.append(str(getattr(error, "code", type(error).__name__)))
            continue
        made += 1
    return made, left


def start_installed(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Installed, and waiting only for its subscription: started where the plan
    says installation starts it."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    start = ports.starter()
    with sessions.transaction() as db:
        # which plans start when installed is kept on each subscription
        if start is None:
            return JobOutcome(counters={"tried": 0, "failed": 0})
        waiting = list(
            db.execute(
                select(
                    ServiceInstance.id,
                    ServiceInstance.subscription_id,
                    ServiceInstance.installed_at,
                ).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.installed_at.is_not(None),
                    ServiceInstance.activated_at.is_(None),
                    ServiceInstance.subscription_id.is_not(None),
                    ServiceInstance.status != ServiceStatus.TERMINATED,
                )
            )
        )
    tried, failed, reasons = 0, 0, set()
    for service_id, subscription_id, installed_at in waiting:
        try:
            with sessions.transaction() as db:
                start(db, tenant_id, subscription_id, job, installed_at)
                try_start(
                    db,
                    get_service(db, tenant_id, service_id),
                    actor_ref=job,
                    now=datetime.now(UTC),
                )
        except Exception as error:  # listed; the other services are done
            failed += 1
            reasons.add(str(getattr(error, "code", type(error).__name__)))
            continue
        tried += 1
    return JobOutcome(
        detail=" ".join(sorted(reasons)) or None,
        counters={"tried": tried, "failed": failed},
    )


def _ask_money_again(
    db: Any, tenant_id: UUID, service_id: UUID, subscription_id: UUID, now: datetime
) -> None:
    """A payment in the same moment as the service was made can leave it "not
    paid": whoever keeps the money is asked, and the cause follows the answer."""
    facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
    if facts is None:
        return
    said = {"source": CauseSource.SUBSCRIPTIONS, "source_ref": "prepaid"}
    held = db.scalar(
        select(ServiceCause.id).where(
            ServiceCause.tenant_id == tenant_id,
            ServiceCause.service_id == service_id,
            ServiceCause.source == CauseSource.SUBSCRIPTIONS,
            ServiceCause.source_ref == "prepaid",
            ServiceCause.lifted_at.is_(None),
        )
    )
    if facts.unpaid_version is None and held is not None:
        lift_cause(
            db,
            tenant_id=tenant_id,
            service_id=service_id,
            actor_ref="run",
            now=now,
            **said,
        )
    elif facts.unpaid_version is not None and facts.may_stop and held is None:
        raise_cause(
            db,
            tenant_id=tenant_id,
            service_id=service_id,
            kind=CauseKind.NOT_PAID,
            actor_ref="run",
            now=now,
            source_version=facts.unpaid_version,
            **said,
        )


def _tell_each(
    sessions: Any,
    tenant_id: UUID,
    told: Sequence[Callable[..., None]],
    said: tuple[Any, ...],
) -> str:
    """One login in a save of its own; the failure's code, else ""."""
    try:
        with sessions.transaction() as db:
            for call in told:
                call(db, tenant_id, *said)
    except Exception as error:  # listed; the other logins are done
        return str(getattr(error, "code", type(error).__name__))
    return ""


def _logins_of_ended(sessions: Any, tenant_id: UUID) -> list[str]:
    """A login whose service ended while nobody could retire it is retired now.
    Saying an ended service again changes nothing. Returns the failures."""
    told = followers(ports.LOGIN_ENDED)
    if not told:
        return []
    with sessions.transaction() as db:
        ids = list(
            db.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.status == ServiceStatus.TERMINATED,
                )
            )
        )
    failures: list[str] = []
    for start in range(0, len(ids), 1000):
        refs = tuple(str(found) for found in ids[start : start + 1000])
        if not _tell_each(sessions, tenant_id, told, (refs,)):
            continue
        for ref in refs:  # one of them fails: the others are not held up
            if code := _tell_each(sessions, tenant_id, told, ((ref,),)):
                failures.append(code)
    return failures


def _missed_hand_overs(sessions: Any, tenant_id: UUID) -> tuple[list[str], set[str]]:
    """A service that changed hands while nobody could take the old password
    away: taken away now. Whoever keeps logins says first which passwords are
    older than that, and only those are touched. Returns the failures, and what
    is listed without being one."""
    told = followers(ports.LOGIN_HANDED_OVER)
    asked = followers(ports.LOGINS_OLDER)
    if not told or not asked:
        return [], set()
    with sessions.transaction() as db:
        changed = db.execute(
            select(ServiceFormerHolder.service_id, func.max(ServiceFormerHolder.until))
            .join(
                ServiceInstance,
                and_(
                    ServiceInstance.tenant_id == ServiceFormerHolder.tenant_id,
                    ServiceInstance.id == ServiceFormerHolder.service_id,
                ),
            )
            .where(
                ServiceFormerHolder.tenant_id == tenant_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
            .group_by(ServiceFormerHolder.service_id)
        ).all()
        since = {str(service_id): until for service_id, until in changed}
        older: set[str] = set()
        undated: set[str] = set()
        for ask in asked:
            found = ask(db, tenant_id, since) if since else ((), ())
            older.update(found[0])
            undated.update(found[1])
    if undated:
        _LOG.warning(
            "changed hands, password of no known date, left as it is: services %s",
            ", ".join(sorted(undated)),
        )
    failures = [
        code
        for ref in sorted(older)
        if (code := _tell_each(sessions, tenant_id, told, (ref, since[ref])))
    ]
    return failures, {"login_password_undated"} if undated else set()


def to_run(tenant_id: UUID, *, untold: str = "") -> Any:
    """``(service, subscription)`` of those the run looks at. ``untold``: what
    the network link answers while nothing is told.

    Told: an ended service only while its switch-off is not confirmed; a stop
    listed while nothing was told waits for a person. Not told: an ended one
    only until it is listed or found off, and while its listed stop is not old."""
    ended = ServiceInstance.status == ServiceStatus.TERMINATED
    unconfirmed = and_(
        ServiceInstance.activated_at.is_not(None),
        ServiceInstance.network_on.is_not(False),
    )
    # no "it is off" of a person about this time off (`running._checked_off`)
    unchecked = or_(
        ServiceInstance.stopped_by_hand_at.is_(None),
        ServiceInstance.stopped_by_hand_at < ServiceInstance.off_since,
    )
    if untold:
        looked = or_(
            and_(
                ServiceInstance.stop_due.is_(True),
                ServiceInstance.stop_old.is_(False),
            ),
            and_(
                unconfirmed,
                ServiceInstance.stop_due.is_(False),
                unchecked,
                or_(
                    ServiceInstance.network_problem.is_(None),
                    ServiceInstance.network_problem != untold[:255],
                ),
            ),
        )
    else:
        # one never told anything is left alone
        looked = and_(
            unconfirmed,
            or_(
                ServiceInstance.stop_due.is_(False),
                ServiceInstance.stop_why.is_not(None),
            ),
            or_(
                unchecked,
                ServiceInstance.network_on.is_(True),
                ServiceInstance.put_back_done_at.is_not(None),
            ),
            or_(
                ServiceInstance.network_problem.is_not(None),
                ServiceInstance.network_on.is_(True),
            ),
        )
    return select(ServiceInstance.id, ServiceInstance.subscription_id).where(
        ServiceInstance.tenant_id == tenant_id,
        or_(~ended, and_(ended, looked)),
    )


def run_services(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    actor = running_job()
    if actor is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    unmade = _for_new_subscriptions(sessions, tenant_id)
    loaded, left = _for_loaded(sessions, tenant_id)
    left = unmade + left
    with sessions.transaction() as db:
        follow_devices_out(db, tenant_id, now)
    # before the services: an ended one's login can then be the new one's, and
    # a new password is what the network is told
    failures: list[str] = []
    listed: set[str] = set()
    try:
        failures += _logins_of_ended(sessions, tenant_id)
    except Exception as error:  # listed; taken again at the next run
        failures.append(str(getattr(error, "code", type(error).__name__)))
    try:
        found, listed = _missed_hand_overs(sessions, tenant_id)
        failures += found
    except Exception as error:
        failures.append(str(getattr(error, "code", type(error).__name__)))
    with sessions.transaction() as db:
        road = ports.network()
        # asked of no service: only whether anything is told at all
        untold = road.hold(db, tenant_id, UUID(int=0), on=False) if road else ""
        ids = list(db.execute(to_run(tenant_id, untold=untold)))
    done, failed, codes = 0, len(failures), set(failures) | listed | set(left)
    for service_id, subscription_id in ids:
        try:
            with sessions.transaction() as db:
                for held in db.scalars(
                    select(ServiceCause).where(
                        ServiceCause.tenant_id == tenant_id,
                        ServiceCause.service_id == service_id,
                        ServiceCause.lifted_at.is_(None),
                        ServiceCause.planned_end <= now,
                    )
                ).all():
                    lift_cause(
                        db,
                        tenant_id=tenant_id,
                        service_id=service_id,
                        source=held.source,
                        source_ref=held.source_ref,
                        actor_ref=actor,
                        now=now,
                    )
                if subscription_id is not None and ports.subscribed():
                    _ask_money_again(db, tenant_id, service_id, subscription_id, now)
                    facts = ports.subscriptions().facts(db, tenant_id, subscription_id)
                    # moved to an account that is stopped
                    if (
                        facts is not None
                        and getattr(facts, "charged_elsewhere", False) is not True
                    ):
                        follow_account_hold(
                            db,
                            get_service(db, tenant_id, service_id),
                            facts.billing_account_id,
                            actor_ref=actor,
                            now=now,
                        )
                    follow_subscription(
                        db,
                        tenant_id=tenant_id,
                        subscription_id=subscription_id,
                        actor_ref=actor,
                        now=now,
                    )
                row = get_service(db, tenant_id, service_id)
                lift_ended_holds(db, row, actor_ref=actor, now=now)
                settle(db, row, actor_ref=actor, now=now)
                # given or taken where addresses are allocated: shown here too
                refresh_addresses(db, row, actor_ref=actor, now=now)
                held_addresses = ports.addresses()
                if held_addresses is not None:
                    held_addresses.free_left(db, tenant_id, service_id, now)
                road = ports.network()
                if road is not None and row.activated_at is not None:
                    tell_network(db, row, actor_ref=actor, now=now)
                    differs = road.follow(db, tenant_id, service_id)
                    row.network_problem = (differs or row.network_problem or "")[
                        :255
                    ] or None
                    if not differs and row.network_on is not None:
                        row.network_problem = None
            # a save of its own, after: a login that can't be made holds back
            # no stop and no putting back; it is told at the next run
            with sessions.transaction() as db:
                make_missing_login(db, get_service(db, tenant_id, service_id))
        except Exception as error:  # listed; the other services are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        done += 1
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={
            "done": done,
            "failed": failed,
            **({"loaded": loaded} if loaded else {}),
            **({"left": len(left)} if left else {}),
        },
    )


__all__ = ["run_services", "start_installed"]
