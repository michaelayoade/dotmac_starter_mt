"""Chasing overdue invoices: cases, reminders, the warning and the stop.

Collections reads what is owed through ``Debts`` and tells people through
``Tell``; the application binds both. Only accounts that pay after they are
invoiced owe anything here: ``Debts`` never returns another's invoice.

The other modules are asked by `Partner`, at the points named below; none of
them is imported.

A stop is never carried out here. The case reports the cause, the subject's
access event says it, services applies it, and it is lifted when the cause ends.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.app_keys import LastRestore, last_restore
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
    switched_off_keys,
)
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.notice_road import (
    full_days_since,
    notice_accepted_at,
    notice_state,
    raise_notice,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.work_calendar import WorkCalendar, calendar_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_collections import service, settings
from dotmac_collections.chasing_models import (
    ChasingCase,
    DisputeStatus,
    Handling,
    InvoiceDispute,
    PersonNeeded,
    ReachedStep,
    ReminderDay,
)
from dotmac_collections.models import (
    PaymentArrangement,
    PaymentArrangementExposure,
    PaymentArrangementInstallment,
    PaymentArrangementSettlementReceipt,
    PaymentArrangementSettlementReversal,
)

ARRANGEMENT_HOLD_PREFIX = service.ARRANGEMENT_HOLD_PREFIX

#: ``accounts(db, tenant_id) -> ids``; ``of_account(db, tenant_id, account_id,
#: now)`` and ``invoice(db, tenant_id, invoice_id, now)`` give the fields of
#: `Debt` as mappings, only for accounts that pay after they are invoiced.
DEBTS_POINT = "collections.debts"
#: ``under_way(db, tenant_id, account_id, invoice_id) -> bool``: true only when
#: the provider has said a payment for it is under way, never for one that was
#: merely opened.
UNDER_WAY_POINT = "collections.under_way"
#: ``offered(db, tenant_id)``, ``agree(ctx, arrangement_id, account_id,
#: invoice_ids, parts)`` and ``end(ctx, arrangement_id, subject_ref)`` (both "" or
#: why not), ``release(db, tenant_id, arrangement_id, subject_ref, now)`` which
#: ends the pause, and ``late_days(db, tenant_id)``.
ARRANGEMENTS_POINT = "collections.arrangements"
#: ``parties(db, tenant_id, customer_id) -> party ids`` told about money.
PEOPLE_POINT = "collections.people"
#: ``never_by_itself(db, tenant_id, account_id, customer_id) -> bool``: marked
#: "never stopped by itself for money".
NEVER_POINT = "collections.never_by_itself"


def partner(point: str) -> Any:
    """Who is composed at a point; ``None``: nobody."""
    try:
        entries = active_contributions(point)
    except ContributionError:
        return None
    return next((e.target for e in entries if isinstance(e, Partner)), None)


def slip_waits(
    db: Session, tenant_id: UUID, account_id: UUID, invoice_id: UUID
) -> bool:
    """A transfer slip for it waits for staff: asked of the same as `under_way`."""
    try:
        entries = active_contributions(UNDER_WAY_POINT)
    except ContributionError:
        return False
    return any(
        said(db, tenant_id, account_id, invoice_id)
        for entry in entries
        if isinstance(entry, Partner)
        and (said := getattr(entry.target, "slip_waits", None)) is not None
    )


def under_way(db: Session, tenant_id: UUID, account_id: UUID, invoice_id: UUID) -> bool:
    """A payment may be on its way: any who can say so at ``UNDER_WAY_POINT``
    says so. Nobody composed there: ``False``."""
    try:
        entries = active_contributions(UNDER_WAY_POINT)
    except ContributionError:
        return False
    return any(
        entry.target.under_way(db, tenant_id, account_id, invoice_id)
        for entry in entries
        if isinstance(entry, Partner)
    )


@dataclass(frozen=True, slots=True)
class Debt:
    """One open invoice of an account that pays after it is invoiced."""

    source_owner: str
    #: The name an arrangement gives the same invoice.
    ref: str
    invoice_id: UUID
    number: str
    account_id: UUID
    account_label: str
    subject_ref: str
    due_at: datetime
    #: As it is shown, with its currency.
    owed: str
    #: The days of grace the account's terms give after the due date
    #: (``postpaid_grace``); ``None``: the terms say nothing, a person looks.
    grace_days: int | None
    customer_id: UUID | None = None
    #: The same amount as figures, for a total; ``None``: only as shown.
    amount: Decimal | None = None
    currency: str = ""
    #: Unused money on the account, in the account's currency.
    on_account: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Line:
    """One invoice of a message: ``step`` when its own step falls today, and
    ``stops_on`` when this message warns of its stop."""

    debt: Debt
    step: ReachedStep | None
    stops_on: date | None = None


class ChasingNotBound(RuntimeError):
    """Chasing is on and no module says what is owed."""


def _owed_by() -> Any:
    found = partner(DEBTS_POINT)
    if found is None:
        raise ChasingNotBound(f"collections: nothing is composed at {DEBTS_POINT}")
    return found


def debts_of(
    db: Session, tenant_id: UUID, account_id: UUID, now: datetime
) -> tuple[Debt, ...]:
    said = _owed_by().of_account(db, tenant_id, account_id, now)
    return tuple(Debt(**one) for one in said)


def debt_of(
    db: Session, tenant_id: UUID, invoice_id: UUID, now: datetime
) -> Debt | None:
    """``None``: paid, credited, gone, or not an account that may owe."""
    one = _owed_by().invoice(db, tenant_id, invoice_id, now)
    return None if one is None else Debt(**one)


def accounts_owing(db: Session, tenant_id: UUID) -> Sequence[UUID]:
    return _owed_by().accounts(db, tenant_id)


def _never_by_itself(db: Session, tenant_id: UUID, debt: Debt | None) -> bool:
    asked = partner(NEVER_POINT)
    if asked is None or debt is None:
        return False
    return bool(asked.never_by_itself(db, tenant_id, debt.account_id, debt.customer_id))


def _who(debt: Debt) -> UUID:
    return debt.customer_id or debt.account_id


def _told_since(db: Session, tenant_id: UUID, who: UUID, first: date) -> bool:
    return (
        db.scalar(
            select(ReminderDay.id)
            .where(
                ReminderDay.tenant_id == tenant_id,
                ReminderDay.customer_ref == who,
                ReminderDay.told_on >= first,
            )
            .limit(1)
        )
        is not None
    )


def reading_back(
    db: Session, tenant_id: UUID, restore: LastRestore | None, now: datetime
) -> bool:
    """A restore isn't confirmed yet, or was a short while ago: the payments made
    in the lost hours are still being read back, so nothing is called missed
    (D-1666)."""
    if restore is None:
        return False
    if restore.confirmed_at is None:
        return True  # still paused: nothing is read back yet
    hours = int(resolve(db, settings.HOURS_AFTER_RESTORE, tenant_id=tenant_id))
    return now < restore.confirmed_at + timedelta(hours=hours)


def _lost_hours_told(
    db: Session, tenant_id: UUID, restore: LastRestore | None, first: date
) -> bool:
    """The hours a restore lost count as told: a reminder given in them isn't
    known here. Asked where a new reminder is decided on, never of a warning
    and never of a message already made."""
    return (
        restore is not None
        and company_day(db, tenant_id, restore.restored_until) >= first
    )


def _reminder_gap_from(db: Session, tenant_id: UUID, today: date) -> date:
    """A reminder waits while the customer was told on or after this day."""
    days = int(resolve(db, settings.DAYS_BETWEEN, tenant_id=tenant_id))
    return today - timedelta(days=max(days, 1) - 1)


def _take_turn(
    db: Session,
    tenant_id: UUID,
    kind: str,
    debt: Debt,
    lines: Sequence[Line],
    today: date,
) -> ReminderDay | None:
    """Write the day down before telling; ``None``: another road has it."""
    row = ReminderDay(
        tenant_id=tenant_id,
        customer_ref=_who(debt),
        account_ref=debt.account_id,
        kind=kind,
        told_on=today,
        invoices=[_named(x.debt, x.stops_on) for x in lines],
    )
    try:
        with db.begin_nested():
            db.add(row)
    except IntegrityError:
        return None
    return row


def _named(debt: Debt, stops_on: date | None) -> dict[str, Any]:
    return {
        "id": str(debt.invoice_id),
        "account": str(debt.account_id),
        "ref": debt.ref,
        "warned": stops_on is not None,
        "stops_on": None if stops_on is None else stops_on.isoformat(),
    }


def _tell_or_free(
    db: Session,
    tenant_id: UUID,
    turn: ReminderDay,
    step: ReachedStep,
    key: str,
    lines: Sequence[Line],
    now: datetime,
) -> int:
    """Tell; when nobody could be, the day is free again. Only the day's row goes:
    what the notices module wrote about why stays for staff to see."""
    made = _tell(db, tenant_id, step, key, lines, now)
    if not made:
        db.delete(turn)
        db.flush()
    return made


def _total(lines: Sequence[Line]) -> str:
    sums: dict[str, Decimal] = {}
    for line in lines:
        if line.debt.amount is None:
            return " + ".join(x.debt.owed for x in lines)
        sums[line.debt.currency] = (
            sums.get(line.debt.currency, Decimal(0)) + line.debt.amount
        )
    return " and ".join(f"{code} {amount}" for code, amount in sorted(sums.items()))


def _money_there(lines: Sequence[Line]) -> list[str]:
    """ "On your account: X. Still to pay: Y.", where money is waiting there."""
    first = lines[0].debt
    there = first.on_account
    if not there or any(
        x.debt.amount is None or x.debt.currency != first.currency for x in lines
    ):
        return []
    owed = sum((x.debt.amount or Decimal(0) for x in lines), Decimal(0))
    still = max(owed - there, Decimal(0))
    return [
        f"On your account: {first.currency} {there}. "
        f"Still to pay: {first.currency} {still}."
    ]


def _tell(
    db: Session,
    tenant_id: UUID,
    step: ReachedStep,
    key: str,
    lines: Sequence[Line],
    now: datetime,
) -> int:
    """Queue one message naming every invoice of ``lines``; how many this call
    made."""
    first = lines[0].debt
    people = partner(PEOPLE_POINT)
    parties = (
        []
        if people is None or first.customer_id is None
        else list(people.parties(db, tenant_id, first.customer_id))
    )
    shown = load_display(db, tenant_id).date_format

    def said(line: Line) -> str:
        due = company_day(db, tenant_id, line.debt.due_at).strftime(shown)
        text = f"{line.debt.number}: {line.debt.owed}, due {due}"
        if line.stops_on is not None:
            text += f", service stops {line.stops_on.strftime(shown)}"
        return text

    due_on = company_day(db, tenant_id, min(x.debt.due_at for x in lines))
    stops_on = min((x.stops_on for x in lines if x.stops_on), default=None)
    total = _total(lines)
    return raise_notice(
        db,
        tenant_id,
        f"collections.{step}",
        key=key,
        values={
            "invoice": ", ".join(x.debt.number for x in lines),
            "invoices": "\n".join([*(said(x) for x in lines), *_money_there(lines)]),
            "owed": total,
            "total": total,
            "due_on": due_on,
            "stops_on": stops_on or due_on,
            "how_to_pay": resolve(db, settings.HOW_TO_PAY, tenant_id=tenant_id),
        },
        audiences={"customer": parties},
        stops_on=stops_on if step == ReachedStep.WARNING else None,
        now=now,
    )


#: Which wording a message takes when its invoices are at different steps.
_WEIGHT = (
    ReachedStep.DUE_SOON,
    ReachedStep.DUE_TODAY,
    ReachedStep.OVERDUE,
    ReachedStep.WARNING,
)


def tell_customer(
    db: Session,
    tenant_id: UUID,
    lines: Sequence[Line],
    now: datetime,
    *,
    restore: LastRestore | None,
) -> int:
    """One message for what one customer owes, when a step of any invoice falls
    today: it names them all, and each whose step it is counts as reminded."""
    steps = [x.step for x in lines if x.step is not None]
    if not steps:
        return 0
    today = company_day(db, tenant_id, now)
    step = max(steps, key=_WEIGHT.index)
    lines = sorted(lines, key=lambda x: (x.debt.due_at, x.debt.number))
    debt = lines[0].debt
    # a warning is not spaced out, only one message a day
    first = (
        today
        if step == ReachedStep.WARNING
        else _reminder_gap_from(db, tenant_id, today)
    )
    if _told_since(db, tenant_id, _who(debt), first) or (
        step != ReachedStep.WARNING and _lost_hours_told(db, tenant_id, restore, first)
    ):
        return 0
    turn = _take_turn(db, tenant_id, "reminder", debt, lines, today)
    if turn is None:
        return 0
    key = f"{_who(debt)}:{step}:{today}"
    made = _tell_or_free(db, tenant_id, turn, step, key, lines, now)
    _note_told(db, tenant_id, lines, made, today)
    return made


def _note_told(
    db: Session, tenant_id: UUID, lines: Sequence[Line], made: int, today: date
) -> None:
    """Put on each case what its invoices have now been told."""
    keep_unwarned = not plan_of(db, tenant_id).stop_when_not_reached
    for line in lines:
        if line.step is None:
            continue
        case = open_case(db, tenant_id, line.debt.account_id)
        if case is None:
            continue
        if line.stops_on is None:
            if case.step in (ReachedStep.NONE, ReachedStep.DUE_TODAY):
                case.step = line.step
            continue
        if not made and keep_unwarned:
            # never silently unwarned and so never stopped
            case.needs_person = PersonNeeded.NOT_REACHED
            continue
        case.warned = {**case.warned, line.debt.ref: today.isoformat()}
        tried = dict(case.tries.get(line.debt.ref, {}))
        tried["named"] = line.stops_on.isoformat()
        case.tries = {**case.tries, line.debt.ref: tried}
        if case.stopped_at is None:
            case.step = ReachedStep.WARNING
    db.flush()


def _tell_stop(
    db: Session,
    tenant_id: UUID,
    debts: Sequence[Debt],
    today: date,
    now: datetime,
) -> int:
    """The stop notice of one account: one message naming what it is for. Never
    held back; it takes the day."""
    lines = [Line(d, None) for d in debts]
    account = debts[0].account_id
    if _take_turn(db, tenant_id, "stop", debts[0], lines, today) is None:
        return 0  # said already today
    return _tell(
        db,
        tenant_id,
        ReachedStep.STOPPED,
        f"{account}:{ReachedStep.STOPPED}:{today}",
        lines,
        now,
    )


@dataclass(frozen=True, slots=True)
class Plan:
    on: bool
    days_before: tuple[int, ...]
    on_due_day: bool
    days_after: tuple[int, ...]
    warning_days: int | None
    stop: bool
    stop_working_days_only: bool
    stop_when_not_reached: bool
    #: Days a stop waits, once, for a payment the provider says is under way.
    stop_waits_days: int
    #: Days a stop waits for a transfer slip nobody has looked at; 0: none.
    slip_waits_days: int


def parse_days(written: str) -> tuple[int, ...]:
    """``"7,1"`` as days. Anything that is not days means no step at all."""
    parts = [part.strip() for part in written.split(",") if part.strip()]
    if not all(part.isdigit() for part in parts):
        return ()
    return tuple(sorted({int(part) for part in parts if int(part) > 0}, reverse=True))


def plan_of(db: Session, tenant_id: UUID) -> Plan:
    def said(spec: settings.SettingSpec):  # type: ignore[type-arg]
        return resolve(db, spec, tenant_id=tenant_id)

    warning = parse_days(said(settings.WARNING_DAYS))
    # a value saved before the switch was shut stops nobody either
    stop = settings.STOPS_READY and bool(said(settings.STOP_ON))
    return Plan(
        said(settings.ON),
        parse_days(said(settings.DAYS_BEFORE)),
        said(settings.ON_DUE_DAY),
        parse_days(said(settings.DAYS_AFTER)),
        warning[0] if stop and warning else None,
        stop,
        said(settings.STOP_WORKING_DAYS_ONLY),
        said(settings.STOP_WHEN_NOT_REACHED),
        said(settings.STOP_WAITS_DAYS),
        said(settings.SLIP_WAITS_DAYS),
    )


def reminder_today(
    plan: Plan, calendar: WorkCalendar, due: date, today: date
) -> ReachedStep | None:
    """The reminder that falls today; the latest if several do. A day off moves
    an earlier reminder back and a later one forward."""
    later = [(ReachedStep.OVERDUE, due + timedelta(days=n)) for n in plan.days_after]
    if any(calendar.move(day, "after") == today for _, day in later):
        return ReachedStep.OVERDUE
    if plan.on_due_day and calendar.move(due, "after") == today:
        return ReachedStep.DUE_TODAY
    if any(
        calendar.move(due - timedelta(days=n), "before") == today
        for n in plan.days_before
    ):
        return ReachedStep.DUE_SOON
    return None


def stop_offsets(plan: Plan, grace: int | None) -> tuple[int, int] | None:
    """Days after the due date of the warning and of the stop; ``None``: no stop
    is made. A warning always comes at least a day before: it moves earlier, down
    to the due day, and if there is still no room the stop moves a day later."""
    if not plan.stop or grace is None:
        return None
    wanted = grace - 1 if plan.warning_days is None else plan.warning_days
    warning = max(0, min(wanted, grace - 1))
    return warning, max(grace, warning + 1)


def warning_is_due(plan: Plan, due: date, grace: int | None, today: date) -> bool:
    offsets = stop_offsets(plan, grace)
    return offsets is not None and today >= due + timedelta(days=offsets[0])


def stop_day(
    plan: Plan, due: date, grace: int | None, warned_on: date | None
) -> date | None:
    """The first day a stop may be asked for this invoice; ``None``: none."""
    offsets = stop_offsets(plan, grace)
    if offsets is None or warned_on is None:
        return None
    warning, stop = offsets
    # The customer keeps the time between warning and stop, however late it went.
    return max(due + timedelta(days=stop), warned_on + timedelta(days=stop - warning))


@dataclass(frozen=True, slots=True)
class Cover:
    """Invoices a kept arrangement covers, and those of one that bounced."""

    kept: frozenset[tuple[str, str]]
    bounced: frozenset[tuple[str, str]]


def _bounced(receipts: Sequence, undone: set[UUID]) -> bool:  # type: ignore[type-arg]
    """Money taken back and not recorded again. A receipt is named
    ``<payment>:<amount>``, so what is left of a payment is the same payment."""

    def payment(receipt) -> str:  # type: ignore[no-untyped-def]
        return str(receipt.settlement_ref).rsplit(":", 1)[0]

    standing = {payment(r) for r in receipts if r.id not in undone}
    return any(payment(r) not in standing for r in receipts if r.id in undone)


def arrangement_cover(
    db: Session, tenant_id: UUID, subject_ref: str, now: datetime, late_days: int
) -> Cover:
    """Kept or not is what was really paid: less than the parts that are more
    than ``late_days`` late is not kept. A payment taken back no longer counts,
    and its arrangement is not kept until a person has looked."""
    today = company_day(db, tenant_id, now)
    kept: set[tuple[str, str]] = set()
    bounced: set[tuple[str, str]] = set()
    rows = db.scalars(
        select(PaymentArrangement).where(
            PaymentArrangement.tenant_id == tenant_id,
            PaymentArrangement.subject_ref == subject_ref,
            PaymentArrangement.lifecycle.in_(("accepted", "completed", "defaulted")),
        )
    ).all()
    for row in rows:

        def of(model, arrangement_id=row.id):  # type: ignore[no-untyped-def]
            return db.scalars(
                select(model).where(
                    model.tenant_id == tenant_id,
                    model.arrangement_id == arrangement_id,
                )
            ).all()

        covered = {
            (e.source_owner, e.exposure_ref) for e in of(PaymentArrangementExposure)
        }
        receipts = of(PaymentArrangementSettlementReceipt)
        undone = set(
            db.scalars(
                select(PaymentArrangementSettlementReversal.receipt_id).where(
                    PaymentArrangementSettlementReversal.tenant_id == tenant_id,
                    PaymentArrangementSettlementReversal.receipt_id.in_(
                        [r.id for r in receipts]
                    ),
                )
            )
        )
        if _bounced(receipts, undone):
            bounced |= covered
            continue
        if row.lifecycle != "accepted":
            continue
        paid = sum(r.settled_amount for r in receipts if r.id not in undone)
        late = sum(
            part.amount
            for part in of(PaymentArrangementInstallment)
            if company_day(db, tenant_id, service._stored_utc(part.due_at))
            + timedelta(days=late_days)
            < today
        )
        if paid >= late:
            kept |= covered
    return Cover(frozenset(kept), frozenset(bounced))


def _disputed(db: Session, tenant_id: UUID) -> set[UUID]:
    return {
        found
        for found in db.scalars(
            select(InvoiceDispute.invoice_id).where(
                InvoiceDispute.tenant_id == tenant_id,
                InvoiceDispute.status == DisputeStatus.OPEN,
            )
        )
        if found is not None
    }


def _held_by_others(db: Session, scope: TenantScope, subject_ref: str) -> bool:
    """A live hold that is not an arrangement's: arranged invoices are left out
    one by one, so its hold on the whole account says nothing here."""
    return any(
        not ref.startswith(ARRANGEMENT_HOLD_PREFIX)
        for ref in service._live_hold_refs(db, scope, subject_ref)
    )


def open_case(db: Session, tenant_id: UUID, account_id: UUID) -> ChasingCase | None:
    return db.scalar(
        select(ChasingCase)
        .where(
            ChasingCase.tenant_id == tenant_id,
            ChasingCase.account_id == account_id,
            ChasingCase.closed_on.is_(None),
        )
        .with_for_update()
    )


def accounts_with_open_case(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(ChasingCase.account_id).where(
                ChasingCase.tenant_id == tenant_id, ChasingCase.closed_on.is_(None)
            )
        )
    )


def chase_account(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    now: datetime,
    late_days: int,
    lines: list[Line],
) -> int:
    """Bring one account up to date: its case and its stop. What it would tell
    goes into ``lines``, for `tell_customer`; returns the stop notices made.
    Running again the same day changes nothing."""
    scope = TenantScope(tenant_id)
    plan = plan_of(db, tenant_id)
    today = company_day(db, tenant_id, now)
    calendar = calendar_for(db, tenant_id)
    found = debts_of(db, tenant_id, account_id, now) if plan.on else ()
    case = open_case(db, tenant_id, account_id)
    due_of = {d.ref: company_day(db, tenant_id, d.due_at) for d in found}
    overdue = sorted(
        (d for d in found if due_of[d.ref] < today), key=lambda d: due_of[d.ref]
    )
    warn_now = [
        d for d in found if warning_is_due(plan, due_of[d.ref], d.grace_days, today)
    ]
    if case is None and (overdue or warn_now):
        first = (overdue or warn_now)[0]
        case = ChasingCase(
            tenant_id=tenant_id,
            account_id=account_id,
            account_label=first.account_label,
            subject_ref=first.subject_ref,
            opened_on=today,
            oldest_due=due_of[first.ref],
            step=ReachedStep.NONE,
            handling=Handling.CHASING,
            warned={},
            waited={},
            tries={},
        )
        db.add(case)
        db.flush()
    subject = found[0].subject_ref if found else None
    if subject is None and case is not None:
        subject = case.subject_ref
    cover = Cover(frozenset(), frozenset())
    if subject is not None:
        cover = arrangement_cover(db, tenant_id, subject, now, late_days)
    disputed = _disputed(db, tenant_id)
    chased = [
        d
        for d in found
        if d.invoice_id not in disputed and (d.source_owner, d.ref) not in cover.kept
    ]
    if case is not None:
        _forget_settled(case, chased)
    paused = case is not None and case.handling == Handling.PAUSED
    held = subject is not None and _held_by_others(db, scope, subject)
    never = _never_by_itself(db, tenant_id, found[0] if found else None)
    # no warning of a stop that will not be made by itself
    told_plan = replace(plan, stop=False) if never else plan
    broken = any((d.source_owner, d.ref) in cover.bounced for d in chased)
    listed = case is not None and case.needs_person == PersonNeeded.NOT_REACHED
    blocked = True
    if case is not None:
        case.needs_person = None
        unchecked = not case.arrangement_note
        blocked = (
            not plan.stop or paused or held or bool(never) or (broken and unchecked)
        )
        looked = case.checked_at
        if blocked:
            case.free_since = None
        elif case.free_since is None or looked is None or now - looked > _LOOKED_AWAY:
            case.free_since = now
        case.checked_at = now
        if paused:
            case.tries = {}  # a person has it in hand
    made = 0
    pending: set[str] = set()
    if not paused and not held:
        for debt in chased:
            line = _line(db, tenant_id, told_plan, calendar, case, debt, today)
            if line.stops_on is not None:
                pending.add(debt.ref)
            if line.step is not None or due_of[debt.ref] < today:
                lines.append(line)
    if case is None:
        return made
    changed = False
    if held:
        # V4: after another's hold nothing stops on what was said before it
        if case.stopped_at is not None:
            case.stopped_at, changed = None, True
            case.stopped_for = []
            case.step = ReachedStep.OVERDUE
        case.warned, case.waited = {}, {}
    case.arrangement_broken = "yes" if broken and unchecked else None
    ready = []
    covering = None  # V6: money on the account, spent on the oldest first
    for debt in sorted(chased, key=lambda d: due_of[d.ref]):
        due = due_of[debt.ref]
        if plan.stop and due < today and debt.grace_days is None:
            case.needs_person = PersonNeeded.NO_DAYS_OF_GRACE
        if never:
            offsets = stop_offsets(plan, debt.grace_days)
            if offsets is not None and today >= due + timedelta(days=offsets[1]):
                case.needs_person = PersonNeeded.NEVER_STOPPED_BY_ITSELF
            continue
        if broken and unchecked and (debt.source_owner, debt.ref) in cover.bounced:
            continue  # no stop by a bounced payment alone
        if blocked and case.stopped_at is None:
            continue
        warned, handed = _warned_on(db, tenant_id, plan, case, debt, today, now)
        day = stop_day(plan, due, debt.grace_days, warned)
        if day is not None and (named := case.tries.get(debt.ref, {}).get("named")):
            day = max(day, date.fromisoformat(named))  # V3: never before it
        if day is None or today < day:
            continue
        if handed is not None:
            offsets = stop_offsets(plan, debt.grace_days)
            assert offsets is not None  # there is a stop day
            # full days from the handover, not dates
            if not full_days_since(handed, offsets[1] - offsets[0], now):
                continue
        if debt.amount is not None and debt.on_account:
            covering = debt.on_account if covering is None else covering
            if debt.amount <= covering:
                covering -= debt.amount
                case.needs_person = PersonNeeded.MONEY_ON_ACCOUNT
                continue
        if case.stopped_at is None and _slip_holds(
            db, tenant_id, plan, case, debt, today
        ):
            continue
        ready.append(debt)
    if (
        case.needs_person is None
        and not paused
        and (
            any(_failed(case, d.ref) >= MOST_FAILED for d in chased)
            or (
                listed
                and chased
                and not any(_arrived(db, tenant_id, case, d) for d in chased)
            )
        )
    ):
        case.needs_person = PersonNeeded.NOT_REACHED  # until it is settled
    may_ask = not paused and not held
    if plan.stop_working_days_only and not (
        calendar.is_working(today)
        and calendar.hours_between(now, now + timedelta(minutes=1)) > 0
    ):
        may_ask = False
    if case.stopped_at is None and ready and may_ask:
        # money on its way: each invoice is waited for once, for a few days
        asked = [d for d in ready if not _waits(db, tenant_id, plan, case, d, today)]
        if asked:
            case.stopped_at, changed = now, True
            case.stopped_for = sorted(d.ref for d in asked)
            case.step = ReachedStep.STOPPED
        if asked:
            made += _tell_stop(db, tenant_id, asked, today, now)
    elif case.stopped_at is not None:
        # what ripens meanwhile keeps it off as the first did, unless money for
        # it is on its way: a slip or a payment under way holds that too
        kept = {
            d.ref
            for d in ready
            if d.ref in case.stopped_for
            or not (
                _slip_holds(db, tenant_id, plan, case, d, today)
                or _waits(db, tenant_id, plan, case, d, today)
            )
        }
        case.stopped_for = sorted(kept)
        if not kept:
            case.stopped_at, changed = None, True
            case.step = ReachedStep.WARNING if case.warned else ReachedStep.OVERDUE
    # a warning given on the due day keeps the case that remembers it
    live = overdue or [d for d in found if d.ref in case.warned or d.ref in pending]
    if live:
        case.oldest_due = min(due_of[d.ref] for d in live)
    else:
        case.closed_on = today
        case.stopped_at = None
        case.stopped_for = []
        changed = True
    db.flush()
    if changed:
        service._recompute_subject(
            db,
            scope=scope,
            subject_ref=case.subject_ref,
            at=now,
            reason_code="chasing_stop" if case.stopped_at else "chasing_cause_ended",
        )
    return made


#: The warning was handed over; ``""`` is still waiting.
_REACHED: Final = ("accepted", "delivered")
#: The address, or the person, would not take it.
_REFUSED: Final = ("rejected", "suppressed")
#: After so many warnings that never arrived, no more are sent.
MOST_FAILED: Final = 3
#: A case nobody looked at for so long may have been kept from a stop meanwhile.
_LOOKED_AWAY: Final = timedelta(days=1)


def _forget_settled(case: ChasingCase, chased: Sequence[Debt]) -> None:
    """A warning and a wait are kept only while the invoice is still chased: one
    that was paid and bounces, or comes back from a dispute or an arrangement, is
    warned of anew before any stop."""
    refs = {d.ref for d in chased}
    case.warned = {ref: on for ref, on in case.warned.items() if ref in refs}
    case.waited = {ref: on for ref, on in case.waited.items() if ref in refs}
    case.stopped_for = [ref for ref in case.stopped_for if ref in refs]
    case.tries = {ref: n for ref, n in case.tries.items() if ref in refs}


def _failed(case: ChasingCase, ref: str) -> int:
    return int(case.tries.get(ref, {}).get("failed", 0))


def _warning_key(debt: Debt, said: str) -> tuple[str, str]:
    return (
        f"collections.{ReachedStep.WARNING}",
        f"{_who(debt)}:{ReachedStep.WARNING}:{said}",
    )


def _arrived(db: Session, tenant_id: UUID, case: ChasingCase, debt: Debt) -> bool:
    said = case.warned.get(debt.ref)
    if said is None:
        return False
    return notice_state(db, tenant_id, *_warning_key(debt, str(said))) in _REACHED


def _unwarn_one(case: ChasingCase, ref: str) -> None:
    case.warned = {r: on for r, on in case.warned.items() if r != ref}


def _warned_on(
    db: Session,
    tenant_id: UUID,
    plan: Plan,
    case: ChasingCase,
    debt: Debt,
    today: date,
    now: datetime,
) -> tuple[date | None, datetime | None]:
    """The day the warning of this invoice counts from, ``None``: none counts, so
    no stop; and when it was handed over, ``None``: not asked.

    A warning counts only if, from its handing over until now, nothing has kept
    the case from being stopped (``free_since``)."""
    said = case.warned.get(debt.ref)
    if said is None:
        return None, None
    queued = date.fromisoformat(str(said))
    if case.stopped_at is not None and debt.ref in case.stopped_for:
        return queued, None  # the stop rests on what made it
    since = case.free_since
    if since is None:  # a stop stands and something blocks: nothing more counts
        return None, None
    since_day = company_day(db, tenant_id, since)
    code, key = _warning_key(debt, str(said))
    state = notice_state(db, tenant_id, code, key)
    handed = None
    if state in _REACHED:
        handed = notice_accepted_at(db, tenant_id, code, key)
        if (handed is None and queued >= since_day) or (
            handed is not None and handed >= since
        ):
            day = queued if handed is None else company_day(db, tenant_id, handed)
            case.tries = {
                r: {k: v for k, v in n.items() if k != "failed"}
                for r, n in case.tries.items()
            }
            return max(queued, day), handed
        _unwarn_one(case, debt.ref)  # something came between: given again
        return None, None
    # "could not be sent" only: one still waiting may yet arrive
    if plan.stop_when_not_reached and state not in ("", "unknown"):
        if queued < since_day:
            _unwarn_one(case, debt.ref)
            return None, None
        # full days from when this was first seen, as from a handing over
        tried = dict(case.tries.get(debt.ref, {}))
        mark, _, seen = str(tried.get("unsent", "")).partition("|")
        if mark != str(said):
            seen = now.isoformat()
            case.tries = {**case.tries, debt.ref: tried | {"unsent": f"{said}|{seen}"}}
        first = datetime.fromisoformat(seen)
        return max(queued, company_day(db, tenant_id, first)), first
    if not state:  # still waiting; a person is told after a day
        if queued < today - timedelta(days=1):
            case.needs_person = PersonNeeded.NOT_REACHED
        return None, None
    # it will not reach them: a person sees it, and it is given again
    case.needs_person = PersonNeeded.NOT_REACHED
    if state == "unknown":
        _unwarn_one(case, debt.ref)
    elif queued < today:
        _unwarn_one(case, debt.ref)
    # only what says something about the address counts; our own mail faults
    # ("failed") are given again for as long as it takes
    if state in _REFUSED and queued < today:
        tried = dict(case.tries.get(debt.ref, {}))
        tried["failed"] = _failed(case, debt.ref) + 1
        case.tries = {**case.tries, debt.ref: tried}
    return None, None


def _slip_holds(
    db: Session,
    tenant_id: UUID,
    plan: Plan,
    case: ChasingCase,
    debt: Debt,
    today: date,
) -> bool:
    """A slip waiting for staff holds the stop for the days set, once for each
    invoice. On the last of them staff are told, and there is still no stop."""
    if not plan.slip_waits_days or not slip_waits(
        db, tenant_id, debt.account_id, debt.invoice_id
    ):
        return False
    tried = dict(case.tries.get(debt.ref, {}))
    first = date.fromisoformat(tried.setdefault("slip", today.isoformat()))
    case.tries = {**case.tries, debt.ref: tried}
    last = first + timedelta(plan.slip_waits_days)
    if today >= last:
        case.needs_person = PersonNeeded.SLIP_WAITS
    return today <= last


def _waits(
    db: Session,
    tenant_id: UUID,
    plan: Plan,
    case: ChasingCase,
    debt: Debt,
    today: date,
) -> bool:
    if not under_way(db, tenant_id, debt.account_id, debt.invoice_id):
        return False
    first = case.waited.get(debt.ref)
    if first is None:
        case.waited = {**case.waited, debt.ref: today.isoformat()}
        first = today.isoformat()
    return today < date.fromisoformat(str(first)) + timedelta(plan.stop_waits_days)


def _line(
    db: Session,
    tenant_id: UUID,
    plan: Plan,
    calendar: WorkCalendar,
    case: ChasingCase | None,
    debt: Debt,
    today: date,
) -> Line:
    due = company_day(db, tenant_id, debt.due_at)
    if (
        case is not None
        and debt.ref not in case.warned
        and _failed(case, debt.ref) < MOST_FAILED
        and warning_is_due(plan, due, debt.grace_days, today)
        and calendar.is_working(today)
    ):
        stops_on = stop_day(plan, due, debt.grace_days, today)
        return Line(debt, ReachedStep.WARNING, stops_on)
    return Line(debt, reminder_today(plan, calendar, due, today))


def withdraw_reason(
    db: Session, tenant_id: UUID, key: str, now: datetime
) -> str | None:
    """Asked just before a message is sent; a reason withdraws it, whole. A
    withdrawn warning was never given, so no stop follows from it."""
    ref, step, day = key.split(":")[:3]
    stop = step == ReachedStep.STOPPED
    row = db.scalar(
        select(ReminderDay).where(
            ReminderDay.tenant_id == tenant_id,
            (ReminderDay.account_ref if stop else ReminderDay.customer_ref)
            == UUID(ref),
            ReminderDay.kind == ("stop" if stop else "reminder"),
            ReminderDay.told_on == date.fromisoformat(day),
        )
    )
    if row is None:
        # queued before the day was written down: its key names one invoice
        old = debt_of(db, tenant_id, UUID(ref), now)
        if old is None:
            return "nothing is owed"
        warned = step == ReachedStep.WARNING
        invoices = [_named(old, None) | {"warned": warned}]
        account = old.account_id
    else:
        invoices, account = list(row.invoices), row.account_ref
    debts = [debt_of(db, tenant_id, UUID(one["id"]), now) for one in invoices]
    if stop:
        case = open_case(db, tenant_id, account)
        if case is None or not case.stopped_at:
            return "not stopped"
        # the service stays stopped while any of them is owed: it is still told
        return None if any(debts) else "nothing is owed"
    plan = plan_of(db, tenant_id)
    why = None
    if any(d is None for d in debts):
        why = "something it names is paid"
    elif step == ReachedStep.WARNING and any(
        one.get("stops_on")
        and date.fromisoformat(one["stops_on"]) <= company_day(db, tenant_id, now)
        for one in invoices
    ):
        why = "the stop day it names has passed"  # given anew, with its own day
    elif step != ReachedStep.WARNING and _told_since(
        db, tenant_id, UUID(ref), date.fromisoformat(day) + timedelta(1)
    ):
        why = "a later message replaces it"  # it waited past its day
    else:
        for one, debt in zip(invoices, debts, strict=True):
            assert debt is not None
            case = open_case(db, tenant_id, debt.account_id)
            said = ReachedStep.WARNING if one["warned"] else ReachedStep.OVERDUE
            why = why or _not_now(db, tenant_id, plan, case, debt, said, now)
    if why and step == ReachedStep.WARNING:
        _unwarn(db, tenant_id, invoices, date.fromisoformat(day))
    return why


def _unwarn(
    db: Session,
    tenant_id: UUID,
    invoices: Sequence[Mapping[str, Any]],
    day: date,
) -> None:
    """Forget the warnings a withdrawn message would have given, paid or not: a
    payment that bounces must not find its invoice already warned."""
    meant: dict[UUID, set[str]] = {}
    for one in invoices:
        if one["warned"]:
            meant.setdefault(UUID(one["account"]), set()).add(one["ref"])
    for account_id in sorted(meant):  # always locked in one order
        case = open_case(db, tenant_id, account_id)
        if case is None:
            continue
        case.warned = {
            ref: on
            for ref, on in case.warned.items()
            if not (ref in meant[account_id] and on == day.isoformat())
        }


def _not_now(
    db: Session,
    tenant_id: UUID,
    plan: Plan,
    case: ChasingCase | None,
    debt: Debt,
    step: str,
    now: datetime,
) -> str | None:
    if not plan.on:
        return "chasing is off"
    if step == ReachedStep.WARNING and (
        stop_offsets(plan, debt.grace_days) is None
        or _never_by_itself(db, tenant_id, debt)
    ):
        return "no stop is made"
    if debt.invoice_id in _disputed(db, tenant_id):
        return "disputed"
    cover = arrangement_cover(
        db, tenant_id, debt.subject_ref, now, late_days(db, tenant_id)
    )
    if (debt.source_owner, debt.ref) in cover.kept:
        return "arranged"
    if case is not None and case.handling == Handling.PAUSED:
        return "paused"
    if _held_by_others(db, TenantScope(tenant_id), debt.subject_ref):
        return "on hold"
    if under_way(db, tenant_id, debt.account_id, debt.invoice_id):
        if step != ReachedStep.WARNING or case is None:
            return "a payment is on its way"
        # a warning waits for it once: new pending payments don't keep it away
        today = company_day(db, tenant_id, now)
        tried = dict(case.tries.get(debt.ref, {}))
        first = tried.setdefault("held", today.isoformat())
        case.tries = {**case.tries, debt.ref: tried}
        if today < date.fromisoformat(first) + timedelta(plan.stop_waits_days):
            return "a payment is on its way"
    return None


@dataclass(frozen=True, slots=True)
class Reminder:
    #: Every invoice the message names, oldest first.
    debts: tuple[Debt, ...]
    step: ReachedStep
    today: date


def reminder_by_hand(
    db: Session, tenant_id: UUID, account_id: UUID, now: datetime
) -> tuple[str, Reminder | None]:
    """What a person's "send a reminder now" would send: one message naming what
    is overdue (else the next due), or why none may go. Writes nothing. Only accounts
    that pay after they are invoiced owe anything here."""
    plan = plan_of(db, tenant_id)
    if not plan.on:
        return "off", None
    restore = last_restore(db)
    if reading_back(db, tenant_id, restore, now):
        return "payments_read_back", None
    case = open_case(db, tenant_id, account_id)
    if case is None:
        return "nothing_owed", None
    if case.handling == Handling.PAUSED:
        return "paused", None
    if _held_by_others(db, TenantScope(tenant_id), case.subject_ref):
        return "on_hold", None
    today = company_day(db, tenant_id, now)
    cover = arrangement_cover(
        db, tenant_id, case.subject_ref, now, late_days(db, tenant_id)
    )
    disputed = _disputed(db, tenant_id)
    found = [
        d
        for d in debts_of(db, tenant_id, account_id, now)
        if d.invoice_id not in disputed and (d.source_owner, d.ref) not in cover.kept
    ]
    if not found:
        return "nothing_owed", None
    doubt = [
        d
        for d in found
        if (case.arrangement_broken and (d.source_owner, d.ref) in cover.bounced)
        or under_way(db, tenant_id, d.account_id, d.invoice_id)
    ]
    if doubt:
        return "payment_in_doubt", None
    found.sort(key=lambda d: (d.due_at, d.number))
    calendar = calendar_for(db, tenant_id)
    if _never_by_itself(db, tenant_id, found[0]):
        plan = replace(plan, stop=False)
    if calendar.is_working(today) and any(
        d.ref not in case.warned
        and warning_is_due(
            plan, company_day(db, tenant_id, d.due_at), d.grace_days, today
        )
        for d in found
    ):
        return "warning_due", None  # the run's warning takes the day
    first = _reminder_gap_from(db, tenant_id, today)
    if _told_since(db, tenant_id, _who(found[0]), first) or _lost_hours_told(
        db, tenant_id, restore, first
    ):
        return "already_reminded", None
    due = company_day(db, tenant_id, found[0].due_at)
    if due < today:
        step = ReachedStep.OVERDUE
        found = [d for d in found if company_day(db, tenant_id, d.due_at) < today]
    else:
        step = ReachedStep.DUE_TODAY if due == today else ReachedStep.DUE_SOON
        found = found[:1]
    return "", Reminder(tuple(found), step, today)


def remind_now(db: Session, tenant_id: UUID, account_id: UUID, now: datetime) -> str:
    """Send that message; "" or why none went. It goes by the road of the run's
    own reminder, so it counts in the same limits and quiet hours and takes the
    customer's day. It gives no warning, so no stop follows from it."""
    why, found = reminder_by_hand(db, tenant_id, account_id, now)
    if found is None:
        return why
    debt, step = found.debts[0], found.step
    lines = [Line(d, step) for d in found.debts]
    turn = _take_turn(db, tenant_id, "reminder", debt, lines, found.today)
    if turn is None:
        return "already_reminded"
    key = f"{_who(debt)}:{step}:{found.today}"
    made = _tell_or_free(db, tenant_id, turn, step, key, lines, now)
    return "" if made else "not_sent"


def late_days(db: Session, tenant_id: UUID) -> int:
    """The days a part may be late, kept by whoever agrees arrangements."""
    kept_by = partner(ARRANGEMENTS_POINT)
    return 0 if kept_by is None else int(kept_by.late_days(db, tenant_id))


def mark_not_kept(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Put "not kept" on every agreed arrangement a payment of which bounced,
    and end the pause it made. It stops no service: a person looks first.
    While who keeps the pause is switched off, nothing is marked: a later run
    does it, and ends the pause then."""
    keeper = partner(ARRANGEMENTS_POINT)
    if keeper is None and switched_off_keys(ARRANGEMENTS_POINT):
        return 0
    scope = TenantScope(tenant_id)
    marked = 0
    rows = db.scalars(
        select(PaymentArrangement)
        .where(
            PaymentArrangement.tenant_id == tenant_id,
            PaymentArrangement.lifecycle == "accepted",
        )
        .with_for_update()
    ).all()
    for row in rows:
        receipts = db.scalars(
            select(PaymentArrangementSettlementReceipt).where(
                PaymentArrangementSettlementReceipt.tenant_id == tenant_id,
                PaymentArrangementSettlementReceipt.arrangement_id == row.id,
            )
        ).all()
        undone = set(
            db.scalars(
                select(PaymentArrangementSettlementReversal.receipt_id).where(
                    PaymentArrangementSettlementReversal.tenant_id == tenant_id,
                    PaymentArrangementSettlementReversal.receipt_id.in_(
                        [r.id for r in receipts]
                    ),
                )
            )
        )
        if not _bounced(receipts, undone):
            continue
        service.PaymentArrangementService.transition(
            db,
            command=service.ArrangementLifecycleCommandV1(
                uuid5(row.id, "not_kept"),
                f"arrangement.not_kept:{row.id}",
                scope,
                row.id,
                "payment_bounced",
                now,
            ),
            to_state="defaulted",
        )
        if keeper is not None:
            keeper.release(db, tenant_id, row.id, row.subject_ref, now)
        marked += 1
    return marked


__all__ = [
    "ARRANGEMENTS_POINT",
    "DEBTS_POINT",
    "NEVER_POINT",
    "PEOPLE_POINT",
    "UNDER_WAY_POINT",
    "ChasingNotBound",
    "Cover",
    "Reminder",
    "Line",
    "remind_now",
    "tell_customer",
    "under_way",
    "reminder_by_hand",
    "Debt",
    "Plan",
    "accounts_owing",
    "accounts_with_open_case",
    "arrangement_cover",
    "chase_account",
    "debt_of",
    "debts_of",
    "late_days",
    "mark_not_kept",
    "open_case",
    "parse_days",
    "partner",
    "plan_of",
    "reminder_today",
    "stop_day",
    "stop_offsets",
    "warning_is_due",
    "withdraw_reason",
]
