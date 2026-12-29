"""The scheduled runs: charges, pauses that are over and contracts that are.

Each by its own name and one save per account or service."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve_value
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import (
    _asked,
    _cannot_start,
    accounts_to_charge,
    book_change,
    changes_to_book,
    charge_account,
    company_midnight,
    due_to_start_elsewhere,
    give_back,
    line_state,
    mark_charging_off,
    mark_without_account,
    one_time_in,
    paid_parts,
)
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    ChargeKey,
    begun_with,
    charging_since,
    credit_unused,
    still_charging,
    switched_off,
)
from dotmac_subscriptions.next_period import check_service, give_back_if_stale, live_ids
from dotmac_subscriptions.plan_change import settle_upgrade, upgrades_to_settle
from dotmac_subscriptions.price_changes import apply_contract, contracts_waiting
from dotmac_subscriptions.rows import paid_ahead_row, said_row
from dotmac_subscriptions.service import _stored_utc
from dotmac_subscriptions.settings import RENEWAL_LOOKBACK_DAYS, SETUP_NEVER_RAN
from dotmac_subscriptions.sold import (
    cancelled_lines,
    forget_line,
    lines_left,
    take,
)
from dotmac_subscriptions.statuses import ENDED, NotCharged
from dotmac_subscriptions.upgrade_back import take_back_unpaid, upgrades_applied

CHARGE_ACCOUNT_TASK: Final = "subscriptions:charge_one_account"


def _job_context(db: Session, tenant_id: UUID, job: str, now: datetime) -> ListContext:
    """The context a job acts in: itself, among the staff, with no person's
    rights."""
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=None,
        actor_id=job,
        now=now,
        permissions=frozenset(),
        audience=STAFF,
    )


def _lookback(db: Session, tenant_id: UUID) -> int:
    spec = RENEWAL_LOOKBACK_DAYS
    return int(str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)))


def terms_first(
    sessions: Any,
    tenant_id: UUID,
    job: str,
    now: datetime,
    counted: dict[str, int],
    codes: set[str],
) -> None:
    """What happens to lines and terms before anything is charged, and also
    where nothing charges: cancelled sold lines are let go, lines left untaken
    are taken, new prices whose day came are applied. In this order."""
    # first let go of what sales cancelled, before anything is charged for it
    with sessions.transaction() as db:
        gone = cancelled_lines(db, tenant_id)
    for line_id, contract_id, status in gone:
        try:
            with sessions.transaction() as db:
                if status == "waiting":
                    ctx = _job_context(db, tenant_id, job, now)
                    carry_out(
                        ctx,
                        SubscriptionContract,
                        "end",
                        contract_id,
                        reason="The sold line was cancelled",
                        key=Key("job", f"cancelled:{line_id}"),
                    )
                # one that is running already stays: ending it is a person's call
                forget_line(db, tenant_id, line_id)
        except Exception as error:  # stays marked for the next run
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    # sold lines left untaken are tried again: what was missing may be there now
    with sessions.transaction() as db:
        left = lines_left(db, tenant_id)
    for payload in left:
        try:
            with sessions.transaction() as db:
                take(db, tenant_id, payload)
        except Exception as error:  # stays listed with its reason
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    # new prices whose day came: terms, not money, so also with charging off
    with sessions.transaction() as db:
        repriced = contracts_waiting(db, tenant_id)
    for contract_id in repriced:
        try:
            with sessions.transaction() as db:
                apply_contract(db, tenant_id, contract_id, now)
        except Exception as error:  # stays planned
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))


def start_elsewhere(
    sessions: Any,
    tenant_id: UUID,
    job: str,
    now: datetime,
    counted: dict[str, int],
    codes: set[str],
) -> None:
    """What is charged elsewhere starts on its start day: no money is asked
    first. One whose start needs something not filled in stays and says so."""
    with sessions.transaction() as db:
        due = due_to_start_elsewhere(db, tenant_id, now)
    for contract_id in due:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                contract = db.get(SubscriptionContract, contract_id)
                if _cannot_start(ctx, contract):
                    contract.not_charged = NotCharged.something_missing
                    continue
                carry_out(
                    ctx,
                    SubscriptionContract,
                    "activate",
                    contract_id,
                    key=Key("job", f"start:{contract_id}"),
                    reason="Its start day",
                )
                contract.not_charged = NotCharged.charged_elsewhere
        except Exception as error:  # stays waiting and is looked at again
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))


def charge_run(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """One account's fault stays theirs; the run goes on and says how many.
    Switched off meanwhile, it stops: what it was saving then is not saved."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("the charge run is started by the job runner only")
    now = datetime.now(UTC)
    counted = {"asked": 0, "waiting": 0, "too_old": 0, "unpriced": 0, "failed": 0}
    codes: set[str] = set()
    terms_first(sessions, tenant_id, job, now, counted, codes)
    start_elsewhere(sessions, tenant_id, job, now, counted, codes)
    # the difference of a change of plan, once each
    # letting go and taking sold lines ask nothing; from here money is asked
    with sessions.transaction() as db:
        began = begun_with(db, tenant_id)  # this run charges for this switch only
        from_day = charging_since(db, tenant_id, now)
        if from_day is None:
            mark_charging_off(db, tenant_id, now)
            return JobOutcome(detail="charging_off", counters=counted)
        since = company_midnight(db, tenant_id, from_day)
    with sessions.transaction() as db:
        changes = changes_to_book(db, tenant_id, since)
    for change_id in changes:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                book_change(ctx, change_id)
                still_charging(db, tenant_id, began)
        except switched_off():
            return JobOutcome(detail="charging_off", counters=counted)
        except Exception as error:  # stays to be booked
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    # an upgrade paid since the last run: the renewal asks the new price
    _, unsettled = _settle(sessions, tenant_id, job, now)
    counted["failed"] += len(unsettled)
    codes.update(unsettled)
    # an upgrade whose money went back: warned, or taken back, before the
    # renewal asks a price
    with sessions.transaction() as db:
        upgraded = upgrades_applied(db, tenant_id, now)
    for change_id in upgraded:
        try:
            with sessions.transaction() as db:
                take_back_unpaid(_job_context(db, tenant_id, job, now), change_id)
        except Exception as error:  # tried again at the next run
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    # periods paid ahead that can no longer be used are given back first
    with sessions.transaction() as db:
        paid_ahead = live_ids(db, tenant_id)
    for period_id in paid_ahead:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                give_back_if_stale(ctx, period_id)
        except Exception as error:  # stays held, and is looked at next run
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    with sessions.transaction() as db:
        mark_without_account(db, tenant_id)
        accounts = accounts_to_charge(db, tenant_id)
    for account in accounts:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                report = charge_account(ctx, account, now, from_day)
                still_charging(db, tenant_id, began)
        except switched_off():
            return JobOutcome(detail="charging_off", counters=counted)
        except Exception as error:  # listed; the other accounts are charged
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        for name in ("asked", "waiting", "too_old", "unpriced"):
            counted[name] += len(getattr(report, name))
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


def terms_run(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Where nothing charges here: the lines and terms still move (`terms_first`),
    as the first part of `charge_run` does where it does."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    counted = {"failed": 0}
    codes: set[str] = set()
    now = datetime.now(UTC)
    terms_first(sessions, tenant_id, job, now, counted, codes)
    start_elsewhere(sessions, tenant_id, job, now, counted, codes)
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


class ChargeAccountArgs(BaseModel):
    billing_account_id: UUID


def charge_one_account(db: Session, args: ChargeAccountArgs, context: Any) -> None:
    """What the hourly run does for one account, at once; that run still comes
    and covers a failure here."""
    tenant_id = context.tenant_id
    now = datetime.now(UTC)
    began = begun_with(db, tenant_id)
    from_day = charging_since(db, tenant_id, now)
    if from_day is None:
        return
    ctx = _job_context(db, tenant_id, running_job() or CHARGE_ACCOUNT_TASK, now)
    try:
        with db.begin_nested():
            # the customer is told at once that the change is not paid
            applied = upgrades_applied(db, tenant_id, now, args.billing_account_id)
            for change_id in applied:
                take_back_unpaid(ctx, change_id)
            charge_account(ctx, args.billing_account_id, now, from_day)
            still_charging(db, tenant_id, began)
    except switched_off():
        return


class CheckNextPeriodArgs(BaseModel):
    contract_id: UUID


def check_next_period(db: Session, args: CheckNextPeriodArgs, context: Any) -> None:
    """Queued by a change of terms, plan, account or end."""
    tenant_id = context.tenant_id
    job = running_job()
    if job is None:
        raise RuntimeError("this runs as a task only")
    ctx = _job_context(db, tenant_id, job, datetime.now(UTC))
    check_service(ctx, args.contract_id, right="billing.funding.release")


def _each(
    sessions: Any,
    context: Any,
    due: Callable[[Session, UUID, datetime], list[UUID]],
    step: str,
) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        found = due(db, tenant_id, now)
        day = company_day(db, tenant_id, now)
    done, failed, codes = 0, 0, set()
    for record_id in found:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                carry_out(
                    ctx,
                    SubscriptionContract,
                    step,
                    record_id,
                    key=Key("job", f"{step}:{record_id}:{day}"),
                    reason="scheduled",
                )
        except Exception as error:  # listed; the others are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        done += 1
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={"done": done, "failed": failed},
    )


def planned_steps(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """End or suspend what was planned, the day after its last day."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        day = company_day(db, tenant_id, now)
        found = db.execute(
            select(
                SubscriptionContract.id,
                SubscriptionContract.planned_step,
                SubscriptionContract.planned_reason,
                SubscriptionContract.planned_on,
            ).where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.planned_on < day,
                SubscriptionContract.status.not_in(ENDED),
                # a paused one has nothing to suspend: it waits for the pause
                or_(
                    SubscriptionContract.planned_step != "suspend",
                    SubscriptionContract.status != "paused",
                ),
            )
        ).all()
    done, failed, codes = 0, 0, set()
    for record_id, step, reason, planned_on in found:
        try:
            with sessions.transaction() as db:
                # a run that is late dates it as if it had run on time
                closes = company_midnight(db, tenant_id, planned_on + timedelta(days=1))
                ctx = _job_context(db, tenant_id, job, min(now, closes))
                carry_out(
                    ctx,
                    SubscriptionContract,
                    step,
                    record_id,
                    key=Key("job", f"planned:{record_id}:{day}"),
                    reason=reason or "planned",
                )
                held = db.get(SubscriptionContract, record_id)
                if held is not None:
                    held.planned_step = held.planned_on = None
        except Exception as error:  # stays planned and is listed
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        done += 1
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={"done": done, "failed": failed},
    )


def _pauses_over(db: Session, tenant_id: UUID, now: datetime) -> list[UUID]:
    return list(
        db.scalars(
            select(SubscriptionContract.id).where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.status == "paused",
                SubscriptionContract.paused_until < company_day(db, tenant_id, now),
                # never lifts a pause that something else stands behind too
                SubscriptionContract.causes.in_(("holiday", "staff")),
            )
        )
    )


def _contracts_over(db: Session, tenant_id: UUID, now: datetime) -> list[UUID]:
    """Active or suspended with a declared end that has passed. A prepaid one
    with paid time left waits until that is over."""
    found = db.scalars(
        select(SubscriptionContract.id)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContract.status.in_(("active", "suspended")),
            SubscriptionContractVersion.state == "effective",
            SubscriptionContractVersion.declared_ends_at <= now,
        )
    ).all()
    return [item for item in found if not _paid_ahead(db, tenant_id, item, now)]


def _paid_ahead(db: Session, tenant_id: UUID, contract_id: UUID, now: datetime) -> bool:
    lines = db.scalars(
        select(SubscriptionContractLine.contract_line_key)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
        .distinct()
    )
    for line_key in lines:
        history = _asked(db, tenant_id, line_key)
        if not history or history[-1].period_index is not None:
            continue
        if said_row(history[-1]) and not paid_ahead_row(
            db, tenant_id, db.get(SubscriptionContract, contract_id), history[-1]
        ):
            continue
        state = line_state(db, tenant_id, history[-1])
        if state is not None and state.state == "paid" and state.ends_at:
            if state.ends_at + timedelta(days=history[-1].moved_days) > now:
                return True
    return False


def settle_upgrades(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Ask for the difference of an upgrade, apply what was paid, let lapse what
    was not."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    stood, failed = _settle(sessions, tenant_id, job, datetime.now(UTC))
    counted = {"applied": 0, "lapsed": 0, "waiting": 0, "failed": len(failed)}
    for stands in stood:
        counted[stands] += 1
    return JobOutcome(detail=" ".join(sorted(set(failed))) or None, counters=counted)


def _settle(
    sessions: Any, tenant_id: UUID, job: Any, now: datetime
) -> tuple[list[str], list[str]]:
    """Each waiting upgrade once: where each stands, and what failed."""
    with sessions.transaction() as db:
        found = upgrades_to_settle(db, tenant_id, now)
    stood: list[str] = []
    failed: list[str] = []
    for change_id in found:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                stands = settle_upgrade(ctx, change_id)
        except switched_off():
            break  # off is no failed change of plan; the next run finds it again
        except Exception as error:  # listed; the others are done
            failed.append(str(getattr(error, "code", type(error).__name__)))
            continue
        stood.append(stands)
    return stood, failed


def end_pauses(sessions: Any, scope: object, context: Any) -> JobOutcome:
    return _each(sessions, context, _pauses_over, "activate")


def expire_subscriptions(sessions: Any, scope: object, context: Any) -> JobOutcome:
    return _each(sessions, context, _contracts_over, "expire")


def _ended_ahead(db: Session, tenant_id: UUID, now: datetime) -> list[Any]:
    """(line key, number, days moved, when the service ended, never ran) of what
    is to be given back for services that ended lately: the last charge of each
    line on a plan that gives unused days back, and every charge of a service
    that never ran, whatever its plan says. A change of plan still to be booked
    is booked first."""
    since = company_day(db, tenant_id, now - timedelta(days=_lookback(db, tenant_id)))
    rows = db.execute(
        select(
            SubscriptionContract.id,
            SubscriptionContractVersion.ends_at,
            SubscriptionContract.started_on,
            SubscriptionContract.count_rule,
        )
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContract.status.in_(ENDED),
            SubscriptionContract.ended_on >= since,
            SubscriptionContractVersion.state == "ended",
            SubscriptionContractVersion.ends_at.is_not(None),
        )
    ).all()
    found = []
    for contract_id, ends_at, started_on, count_rule in rows:
        # sold to start when installed, and never started
        never_ran = count_rule is not None and started_on is None
        lines = db.execute(
            select(SubscriptionContractLine.contract_line_key)
            .join(
                SubscriptionContractVersion,
                SubscriptionContractVersion.id
                == SubscriptionContractLine.contract_version_id,
            )
            .join(
                OfferVersion,
                OfferVersion.id == SubscriptionContractLine.offer_version_id,
            )
            .join(Offer, Offer.id == OfferVersion.offer_id)
            .where(
                SubscriptionContractVersion.tenant_id == tenant_id,
                SubscriptionContractVersion.contract_id == contract_id,
                *(() if never_ran else (Offer.unused_comes_back.is_(True),)),
            )
            .distinct()
        ).scalars()
        for line_key in lines:
            history = _asked(db, tenant_id, line_key)
            unbooked = db.scalar(
                select(SubscriptionPlanChange.id)
                .where(
                    SubscriptionPlanChange.tenant_id == tenant_id,
                    SubscriptionPlanChange.contract_line_key == line_key,
                    SubscriptionPlanChange.booked.is_(False),
                )
                .limit(1)
            )
            if history and unbooked is None:
                for row in history if never_ran else history[-1:]:
                    found.append(
                        (
                            line_key,
                            row.number,
                            row.moved_days,
                            _stored_utc(ends_at),
                            never_ran,
                        )
                    )
    return found


def _add_ons_ended(db: Session, tenant_id: UUID, now: datetime) -> list[Any]:
    """The same for an add-on ended on a service that runs on: what was paid
    ahead of its last day, where the service's plan gives unused days back."""
    since = now - timedelta(days=_lookback(db, tenant_id))
    held = (
        select(
            SubscriptionContractLine.contract_line_key,
            SubscriptionContractVersion.contract_id,
            SubscriptionContractVersion.state,
            SubscriptionContractVersion.ends_at,
        )
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .join(
            SubscriptionContract,
            SubscriptionContract.id == SubscriptionContractVersion.contract_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContract.status.not_in(ENDED),
            SubscriptionContractLine.add_on.is_(True),
        )
    )
    ends: dict[tuple[UUID, UUID], list[datetime]] = {}
    still: set[tuple[UUID, UUID]] = set()
    for line_key, contract_id, state, ends_at in db.execute(held):
        if state == "effective":
            still.add((line_key, contract_id))
        elif state == "superseded" and ends_at is not None:
            ends.setdefault((line_key, contract_id), []).append(_stored_utc(ends_at))
    found = []
    for (line_key, contract_id), closed in ends.items():
        removed = max(closed)
        if (line_key, contract_id) in still or not since <= removed <= now:
            continue
        gives_back = db.scalar(
            select(Offer.unused_comes_back)
            .join(OfferVersion, OfferVersion.offer_id == Offer.id)
            .join(
                SubscriptionContractLine,
                SubscriptionContractLine.offer_version_id == OfferVersion.id,
            )
            .join(
                SubscriptionContractVersion,
                SubscriptionContractVersion.id
                == SubscriptionContractLine.contract_version_id,
            )
            .where(
                SubscriptionContractVersion.tenant_id == tenant_id,
                SubscriptionContractVersion.contract_id == contract_id,
                SubscriptionContractVersion.state == "effective",
                SubscriptionContractLine.add_on.is_(False),
            )
            .limit(1)
        )
        history = _asked(db, tenant_id, line_key)
        if gives_back and history:
            found.append(
                (line_key, history[-1].number, history[-1].moved_days, removed, False)
            )
    return found


def _one_time_back(
    db: Session, tenant_id: UUID
) -> list[tuple[ChargeKey, datetime, Decimal]]:
    """Ended services that never ran whose one-time price goes back: as staff
    said, or as the setting says."""
    setting = resolve_value(
        db, SETUP_NEVER_RAN.domain, SETUP_NEVER_RAN.key, tenant_id=tenant_id
    )
    said = SubscriptionContract.setup_back.is_(True)
    if str(setting) == "give_back":
        said = or_(said, SubscriptionContract.setup_back.is_(None))
    return [
        (key, _stored_utc(contract.setup_due), share)
        for contract in db.scalars(
            select(SubscriptionContract).where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.status.in_(ENDED),
                SubscriptionContract.setup_due.is_not(None),
                SubscriptionContract.count_rule.is_not(None),
                SubscriptionContract.started_on.is_(None),
                said,
            )
        )
        for key, share, _left in one_time_in(db, tenant_id, contract)
    ]


def credit_unused_days(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """What was paid ahead for days after a service ended is credited."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        due = [
            *_ended_ahead(db, tenant_id, now),
            *_add_ons_ended(db, tenant_id, now),
        ]
    done, failed, codes = 0, 0, set()
    for line_key, number, moved, ended_at, never_ran in due:
        try:
            with sessions.transaction() as db:
                ctx = _job_context(db, tenant_id, job, now)
                row = db.scalars(
                    select(SubscriptionLineCharge).where(
                        SubscriptionLineCharge.tenant_id == tenant_id,
                        SubscriptionLineCharge.contract_line_key == line_key,
                        SubscriptionLineCharge.number == number,
                    )
                ).one()
                # nothing of it was used: all days of what was paid come back
                until = ended_at
                if never_ran and row.starts_at is not None:
                    until = min(ended_at, _stored_utc(row.starts_at))
                elif never_ran:
                    state = line_state(db, tenant_id, row)
                    if state is not None and state.starts_at is not None:
                        until = min(ended_at, _stored_utc(state.starts_at))
                given = [
                    give_back(
                        ctx,
                        part,
                        part.left,
                        until,
                        "service ended",
                        moved=moved,
                    )
                    for part in paid_parts(db, tenant_id, row)
                ]
        except Exception as error:  # listed; the others are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        done += any(given)
    with sessions.transaction() as db:
        back = _one_time_back(db, tenant_id)
    for key, due_at, share in back:
        try:
            with sessions.transaction() as db:
                # nothing was delivered: all of it, to the account, never paid out
                note = credit_unused(
                    _job_context(db, tenant_id, job, now),
                    key,
                    due_at,
                    "never delivered",
                    share=share,
                    ref=key.source_fact_version,
                    # no days of it are used: what went back is in the share
                    of_original=True,
                )
        except Exception as error:  # listed; the others are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
            continue
        done += note is not None
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={"credited": done, "failed": failed},
    )
