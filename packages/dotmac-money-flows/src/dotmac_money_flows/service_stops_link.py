"""Link: a prepaid charge that waits for money stops the service, and paying
starts it again. Runs where money-flows and services both do.

A stop is sent only when its customer was told (``stop_told``): at once where
that was so already, else by the run.

Where the code keeps charging shut (`shut_by_code`), nobody is warned or
stopped; the mark of what waits is kept.

Switched off, no new stop is sent. "Paid again" still is (``even_off``), or a
customer stopped before would stay off. Switched on again, nobody goes off at
once: the run gives each service that waits one notice with the day it stops,
and stops it on that day if it still waits.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.contributions import Contribution, Follower, Partner, followers
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    register_specs,
    resolve,
    write_owned,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_money_flows.charging_switch import (
    CHARGE_BLOCKERS,
    STOPS_SHUT,
    reaches_real_people,
    shut_by_code,
    stops_without_warning,
)
from dotmac_money_flows.charging_switch import READ as CHARGING_READ
from dotmac_money_flows.charging_switch import SWITCH as CHARGING_SWITCH
from dotmac_money_flows.events import (
    FUNDED_CHARGE_ACCESS_EVENT_TYPE,
    SERVICE_PAID,
    SERVICE_UNPAID,
    STOP_PLANNED,
    STOPS_RESUMING,
)
from dotmac_money_flows.funded_charge import (
    lock_service,
    recheck_service,
    service_access,
    unpriced,
)
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.service_stops import (
    LINK,
    ServiceStopMark,
    mark_of,
    stops_apply,
    untold,
)
from dotmac_money_flows.stop_press import (
    STOP_PRESS_POINT,
    STOPS_COMMAND,
    being_answered,
)
from dotmac_money_flows.stop_told import aware, free_from

STOP_UNPAID = SettingSpec(
    domain=SettingDomain(LINK),
    key="stop_unpaid_services",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Stop a prepaid service when its charge is not paid",
    description="Prepaid charges only. Stops for unpaid invoices are chasing's: "
    "see 'Stop service for non-payment' under Overdue invoices.",
    owned_by=STOPS_COMMAND,
    change_in="Charge services",
)
NOTICE_DAYS = SettingSpec(
    domain=SettingDomain(LINK),
    key="notice_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=90,
    label="Days of notice before stops that were switched off apply again",
)
UNREACHED_STOP_DAYS = SettingSpec(
    domain=SettingDomain(LINK),
    key="unreached_stop_days",
    value_type=SettingValueType("integer"),
    default=14,
    min_value=0,
    max_value=90,
    label="Stop although nobody could be reached, after days",
    description="Prepaid services. Counted from the first message that failed; "
    "0: only when a person presses.",
)
register_specs([STOP_UNPAID, NOTICE_DAYS, UNREACHED_STOP_DAYS])

_NOBODY_TO_TELL = (
    "No messages module is here, so nobody can be told before a stop: "
    "no service is stopped."
)


class _Blocker:
    def why_not(self, db: Session, tenant_id: UUID) -> str | None:
        if not stops_apply(db, tenant_id) or followers(STOP_PLANNED):
            return None
        if stops_without_warning(db, tenant_id):
            return None  # chosen: nobody needs to be told first
        return _NOBODY_TO_TELL


class _Press:
    """What "Charge services" asks of this link."""

    def waiting(self, db: Session, tenant_id: UUID) -> int:
        return untold(db, tenant_id)[0]

    def numbers(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        days = resolve(db, NOTICE_DAYS, tenant_id=tenant_id)
        unreached = resolve(db, UNREACHED_STOP_DAYS, tenant_id=tenant_id)
        return [
            ("Days of notice before stops switched off apply again", str(days)),
            (
                "Stop although nobody could be reached, after days "
                "(0: only when a person presses)",
                str(unreached),
            ),
        ]

    def choose(
        self, db: Session, tenant_id: UUID, stop: bool, person: UUID, why: str
    ) -> None:
        if stop and not followers(STOP_PLANNED) and not being_answered(db):
            raise ConflictError(_NOBODY_TO_TELL, code="blocked")
        write_owned(
            db,
            STOP_UNPAID,
            stop,
            command=STOPS_COMMAND,
            scope=SettingScope.tenant(tenant_id),
            changed_by=SettingChangeContext(actor_party_id=person),
            reason=why,
        )


#: A notice the run has not seen for this long was interrupted (switched off, or
#: not running): it is given again rather than acted on.
_UNSEEN = timedelta(days=1)


def send(
    db: Session,
    tenant_id: UUID,
    *,
    service_reference: str,
    active: bool,
    source_reference: str,
    observed_at: datetime,
    source_version: int,
    policy_version: str,
    correlation_id: str,
) -> None:
    """The message as whoever stops services reads it."""
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=FUNDED_CHARGE_ACCESS_EVENT_TYPE,
        payload={
            "service_reference": service_reference,
            "signal": "PREPAID_DEPLETED",
            "active": active,
            "source_reference": source_reference,
            "observed_at": observed_at.isoformat(),
            "source_version": source_version,
            "policy_version": policy_version,
        },
        correlation_id=correlation_id,
    )


def _mark(db: Session, tenant_id: UUID, service_ref: str) -> ServiceStopMark:
    mark = mark_of(db, tenant_id, service_ref)
    if mark is None:
        mark = ServiceStopMark(tenant_id=tenant_id, service_ref=service_ref, told=False)
        db.add(mark)
    return mark


def _interrupted(mark: ServiceStopMark, now: datetime) -> bool:
    return mark.seen_at is None or now - aware(mark.seen_at) > _UNSEEN


def _free(
    db: Session,
    tenant_id: UUID,
    ref: str,
    *,
    stops_on: date | None,
    since: datetime | None,
    now: datetime,
) -> datetime | None:
    return free_from(
        db,
        tenant_id,
        ref,
        stops_on=stops_on,
        since=since,
        days=max(resolve(db, NOTICE_DAYS, tenant_id=tenant_id), 1),
        unreached_days=resolve(db, UNREACHED_STOP_DAYS, tenant_id=tenant_id),
        now=now,
    )


def _database_now(db: Session) -> datetime:
    found = db.scalar(select(func.now()))
    return datetime.now(UTC) if found is None else aware(found)


def _kept_unpriced(db: Session, tenant_id: UUID, ref: str) -> None:
    """Nothing can price what the service waits for (D-1615): no notice and no
    stop. The mark is kept unseen, so a notice is given anew afterwards."""
    mark = _mark(db, tenant_id, ref)
    mark.stops_on, mark.seen_at = None, None
    db.flush()


def on_unpaid(ctx: Any, **said: Any) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    ref = said["service_reference"]
    if shut_by_code(db) or reaches_real_people(db, tenant_id) or outside_paused(db):
        # shut in code, a test installation, or a restored database whose
        # payments since the backup aren't read back: kept, and the catch-up run
        # takes it up once nothing of that holds
        _mark(db, tenant_id, ref)
        db.flush()
        return
    now = _database_now(db)
    mark = mark_of(db, tenant_id, ref)
    told = mark is not None and mark.told
    if not told and unpriced(db, tenant_id, ref):
        _kept_unpriced(db, tenant_id, ref)
        return
    stops_on = None if mark is None else mark.stops_on
    if mark is not None and not told and _interrupted(mark, now):
        return  # left for the run, which gives the notice anew
    since = None if mark is None or stops_on is None else mark.created_at
    free = (
        None
        if told
        else _free(db, tenant_id, ref, stops_on=stops_on, since=since, now=now)
    )
    if told or (free is not None and free <= now):
        send(db, tenant_id, **said)
        mark = _mark(db, tenant_id, ref)
        mark.told, mark.stops_on = True, None
    else:
        mark = _mark(db, tenant_id, ref)
        mark.seen_at = now
    db.flush()


def on_paid(ctx: Any, **said: Any) -> None:
    send(ctx.db, ctx.tenant_id, **said)
    mark = mark_of(ctx.db, ctx.tenant_id, said["service_reference"])
    if mark is not None:
        ctx.db.delete(mark)
        ctx.db.flush()


def _waiting(db: Session, tenant_id: UUID) -> dict[str, str]:
    """Services with a charge that waits for money, and its policy version."""
    rows = db.execute(
        select(
            FundedChargeInstance.service_ref, FundedChargeInstance.policy_version
        ).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.state == "pending",
            FundedChargeInstance.paid_from.is_(None),
            FundedChargeInstance.service_ref.is_not(None),
        )
    ).all()
    return {row.service_ref: row.policy_version for row in rows}


def standing(db: Session, tenant_id: UUID) -> tuple[LocalizedText, dict] | None:
    """Beside the switch, before it is turned on or off."""
    if shut_by_code(db):
        return (LocalizedText("money_flows.service_stops.shut", STOPS_SHUT), {})
    count, since = untold(db, tenant_id)
    if not count:
        return None
    return (
        LocalizedText(
            "money_flows.service_stops.standing",
            "{count} services have waited for payment since {since} and are "
            "not stopped.",
        ),
        {"count": count, "since": since},
    )


def _resuming(
    db: Session, tenant_id: UUID, waiting: dict[str, str], now: datetime
) -> tuple[int, date | None]:
    """The waiting services whose notice is given anew: no mark, or one that
    was interrupted. Since which day the longest of them waits."""
    marks = {
        mark.service_ref: mark
        for mark in db.scalars(
            select(ServiceStopMark).where(ServiceStopMark.tenant_id == tenant_id)
        )
    }
    refs = [
        ref
        for ref in waiting
        if (
            (mark := marks.get(ref)) is None
            or (not mark.told and _interrupted(mark, now))
        )
        # no notice is given for what can't be priced
        and not unpriced(db, tenant_id, ref)
    ]
    if not refs:
        return 0, None
    oldest = db.scalar(
        select(func.min(FundedChargeInstance.created_at)).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.state == "pending",
            FundedChargeInstance.paid_from.is_(None),
            FundedChargeInstance.service_ref.in_(refs),
        )
    )
    return len(refs), None if oldest is None else company_day(db, tenant_id, oldest)


def _catch_up_one(
    db: Session, tenant_id: UUID, ref: str, policy_version: str, now: datetime
) -> str:
    """One service that waits and was not told: its stop, or a notice. Under the
    service's lock, so a payment at the same moment wins."""
    lock_service(db, tenant_id, ref)
    mark = mark_of(db, tenant_id, ref)
    if (mark is None or not mark.told) and unpriced(db, tenant_id, ref):
        _kept_unpriced(db, tenant_id, ref)
        return "waiting"
    off, source_version = service_access(db, tenant_id, ref)
    if not off:
        return "paid"
    if mark is not None and mark.told:
        return "told"
    today: date = company_day(db, tenant_id, now)
    days = max(resolve(db, NOTICE_DAYS, tenant_id=tenant_id), 1)
    warn = followers(STOP_PLANNED)
    if mark is not None and mark.seen_at is None:
        # it could not be priced (or was kept on a test installation): money
        # that is there is tried first
        recheck_service(db, tenant_id, ref)
        if not warn or stops_without_warning(db, tenant_id):
            mark.seen_at = now  # no notice is due: a later run decides
            return "waiting"
    anew = mark is None or _interrupted(mark, now)
    if anew:
        # stops were off: what was said before doesn't count
        stops_on, since = None, now
    else:
        mark.seen_at = now
        stops_on = mark.stops_on
        since = None if stops_on is None else mark.created_at
    if not (anew and warn):
        free = _free(db, tenant_id, ref, stops_on=stops_on, since=since, now=now)
        if free is not None and free <= now:
            send(
                db,
                tenant_id,
                service_reference=ref,
                active=True,
                source_reference=f"money_flows:service:{ref}",
                observed_at=now,
                source_version=source_version,
                policy_version=policy_version,
                correlation_id=(
                    f"funded-charge:access:catch-up:{ref}:{source_version}"
                ),
            )
            mark = _mark(db, tenant_id, ref)
            mark.told = True
            return "stopped"
        if anew:
            return "nobody_to_warn"  # no notice, so no stop
        if free is not None or (stops_on is not None and stops_on > today):
            return "waiting"
        if not warn:
            return "nobody_to_warn"
    if anew and mark is not None:
        # the notice starts over in a row of its own, so that the row's own
        # time says when it did
        db.delete(mark)
        db.flush()
    mark = _mark(db, tenant_id, ref)
    mark.stops_on, mark.seen_at = today + timedelta(days=days), now
    for tell in warn:
        tell(db, tenant_id, ref, mark.stops_on, now)
    return "warned"


def _forget(db: Session, tenant_id: UUID, ref: str) -> None:
    """A mark of a service that no longer waits says nothing any more. Asked
    again under the lock: a charge may have begun to wait meanwhile."""
    lock_service(db, tenant_id, ref)
    mark = mark_of(db, tenant_id, ref)
    if mark is not None and not service_access(db, tenant_id, ref)[0]:
        db.delete(mark)


def _code(error: Exception) -> str:
    return str(getattr(error, "code", "") or type(error).__name__)


def catch_up(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = context.scheduled_for
    with sessions.transaction() as db:
        closed = shut_by_code(db) is not None
        # not production, with a live connection: nobody is told or stopped
        live = reaches_real_people(db, tenant_id) is not None
        # restored: a payment made since the backup may not be read back yet
        paused = outside_paused(db)
        shut = closed or live or paused
        waiting = _waiting(db, tenant_id)
        count, since = (0, None) if shut else _resuming(db, tenant_id, waiting, now)
        if count:
            stops_on = company_day(db, tenant_id, now) + timedelta(
                days=max(resolve(db, NOTICE_DAYS, tenant_id=tenant_id), 1)
            )
            # services keeps one message for one first day of the notices
            for tell in followers(STOPS_RESUMING):
                tell(db, tenant_id, count, since, stops_on, now)
        marked = db.scalars(
            select(ServiceStopMark.service_ref).where(
                ServiceStopMark.tenant_id == tenant_id
            )
        ).all()
    counted = {"warned": 0, "stopped": 0, "failed": 0}
    faults: set[str] = set()
    for ref in set(marked) - set(waiting):
        try:
            with sessions.transaction() as db:
                _forget(db, tenant_id, ref)
        except Exception as error:  # the next run tries again
            counted["failed"] += 1
            faults.add(_code(error))
    for ref, policy_version in () if shut else waiting.items():
        try:
            with sessions.transaction() as db:
                done = _catch_up_one(db, tenant_id, ref, policy_version, now)
        except Exception as error:  # listed; the next run tries again
            counted["failed"] += 1
            faults.add(_code(error))
        else:
            if done in counted:
                counted[done] += 1
    if closed and waiting:
        faults.add("charging_shut")
    if live:
        faults.add("live_connection")
    if paused:
        faults.add("outside_paused")
    return JobOutcome(detail=" ".join(sorted(faults)) or None, counters=counted)


module = ModuleManifest(
    code=LINK,
    setting_domains=(LINK,),
    version="0.1.0a1",
    joins=("money_flows", "services"),
    job_package="dotmac_money_flows",
    effects=("gives_access",),
    switch=STOP_UNPAID,
    contributions=(
        Contribution(STOP_PRESS_POINT, Partner(LINK, _Press(), part="prepaid stops")),
        Contribution(CHARGE_BLOCKERS, Partner(LINK, _Blocker(), part="prepaid stops")),
    ),
    replaces="money_flows told services of unpaid prepaid charges",
    followers=(
        Follower(
            SERVICE_UNPAID,
            on_unpaid,
            held_because="a stop not sent leaves nothing to end",
        ),
        Follower(SERVICE_PAID, on_paid, even_off=True),
    ),
    jobs=(
        JobSpec(
            code="service_stop_catch_up",
            handler="dotmac_money_flows.service_stops_link:catch_up",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            max_interval_seconds=43_200,  # a notice unseen for a day starts anew
            mode="own_session",
            description="Give notice, and stop once its customer was told, a "
            "service that waits for money.",
            held_because="a stop not sent leaves nothing to end",
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="money_flows.service_stops",
            title=LocalizedText("money_flows.service_stops.title", "Unpaid services"),
            group="billing",
            fields=(
                # the stop switch is written by its presses on "Charge services"
                SettingsField(LINK, NOTICE_DAYS.key, "text", section="stops"),
                SettingsField(LINK, UNREACHED_STOP_DAYS.key, "text", section="stops"),
            ),
            sections=(
                SettingsSection(
                    "stops",
                    LocalizedText("money_flows.service_stops.section", "Stops"),
                ),
            ),
            read=CHARGING_READ,
            standing=standing,
            # fewer days is harder on customers
            manage=CHARGING_SWITCH,
        ),
    ),
)
