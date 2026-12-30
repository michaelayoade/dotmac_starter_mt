"""The charges that wait for their invoice: kept with the reason, tried again by
the run and, on request, by one press."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_billing import (
    DocumentsRefused,
    GetAccountStatementV1,
    get_account_statement,
)
from dotmac_kernel.app_keys import last_restore
from dotmac_kernel.audit_record import running_job, signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import STAFF, ListContext, Worked
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.record_actions import Step, actions_of, carry_out
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, object_session

from dotmac_money_flows.invoice_setup import (
    RETRY_TASK,
    STEP_TASK,
    WaitingCharge,
    WaitingStatus,
)


class RetryArgs(BaseModel):
    waiting_id: UUID


class StepArgs(BaseModel):
    waiting_id: UUID
    step: str
    #: The status when it was asked for, and this asking's own number.
    was: str
    asked: UUID
    #: When the charge was last tried as it was asked for: tried again since,
    #: the step is old and is dropped.
    tried_at: datetime | None = None


def _row(
    db: Session, tenant_id: UUID, key: Any, *, lock: bool = False
) -> WaitingCharge | None:
    """``lock``: for whoever goes on to write, so "Stop" pressed meanwhile is
    neither missed nor written over."""
    query = select(WaitingCharge).where(
        WaitingCharge.tenant_id == tenant_id,
        WaitingCharge.source_system == key.source_system,
        WaitingCharge.source_kind == key.source_kind,
        WaitingCharge.source_fact_id == key.source_fact_id,
        WaitingCharge.source_fact_version == key.source_fact_version,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


#: In the reason of used days nothing can price: "Stop" asks again for these.
UNPRICED: Final = "can't be charged"
#: Nothing anybody sets makes these chargeable.
NEVER: Final = frozenset({"period_over", "period_missing"})
_LISTED: Final = (WaitingStatus.waiting, WaitingStatus.never, WaitingStatus.stopped)


def keep(
    db: Session,
    tenant_id: UUID,
    key: Any,
    billing_account_id: UUID,
    refused: Any,
    held: Money | None = None,
    by_goodwill: bool = False,
) -> str | None:
    """``refused`` is the ``DocumentsRefused`` that says why, returned as kept.
    A charge a person stopped stays stopped."""
    row = _row(db, tenant_id, key, lock=True)
    if row is None:
        row = WaitingCharge(
            tenant_id=tenant_id,
            billing_account_id=billing_account_id,
            source_system=key.source_system,
            source_kind=key.source_kind,
            source_fact_id=key.source_fact_id,
            source_fact_version=key.source_fact_version,
            since=func.now(),
            status=WaitingStatus.waiting,
        )
        db.add(row)
    elif row.status == WaitingStatus.stopped:
        return None
    said = str(refused.said)
    if held is not None:
        said = f"Paid, invoice waiting: {said}"
    elif by_goodwill:
        said = f"Paid by goodwill, invoice waiting: {said}"
    row.held = None if held is None else held.amount
    row.held_currency = None if held is None else held.currency.code
    row.reason = said[:400]
    row.tried_at = func.now()
    row.asked_restore = getattr(refused, "restore", None)
    db.flush()
    if refused.code in NEVER:
        if row.status != WaitingStatus.never:
            _take(db, row, "lapse")
    elif row.status != WaitingStatus.waiting:
        _take(db, row, "wait_again")
    return said[:400]


def _take(db: Session, row: WaitingCharge, step: str) -> None:
    """A step nobody presses. Queued with this save and carried out by its task,
    so no command runs inside whatever is charging."""
    from dotmac_durable_timers import enqueue_task

    asked = uuid4()
    db.flush()  # "now" is the database's: read it back
    enqueue_task(
        db,
        tenant_id=row.tenant_id,
        task=STEP_TASK,
        args=StepArgs(
            waiting_id=row.id,
            step=step,
            was=str(getattr(row.status, "value", row.status)),
            asked=asked,
            tried_at=row.tried_at,
        ),
        dedupe_key=f"money_flows.step:{asked}",
    )


def take_step(db: Session, args: StepArgs, context: Any) -> None:
    """The declared action, once, by the task's own right. What the row became
    meanwhile wins: a close needs it open, a reopening the status it was."""
    job = running_job()
    row = db.get(WaitingCharge, args.waiting_id)
    if job is None or row is None or row.tenant_id != context.tenant_id:
        return
    status = str(getattr(row.status, "value", row.status))
    action = next(
        a for a in WaitingCharge.__kind__.lifecycle.actions if a.code == args.step
    )
    if status not in action.from_states or row.tried_at != args.tried_at:
        return
    if args.step in ("lapse", "wait_again") and status != args.was:
        return
    carry_out(
        ListContext(
            db=db,
            tenant_id=context.tenant_id,
            actor=None,
            actor_id=job,
            now=db.scalar(select(func.now())),
            audience=STAFF,
        ),
        WaitingCharge,
        args.step,
        row.id,
        key=Key("job", f"waiting_step:{args.asked}"),
    )


def reason_of(db: Session, tenant_id: UUID, key: Any) -> str | None:
    """Why this charge has no invoice, or None when nothing is listed."""
    row = _row(db, tenant_id, key)
    if row is None or row.status not in _LISTED:
        return None
    return str(row.reason)


def answered(db: Session, tenant_id: UUID, key: Any, restore: str) -> bool:
    """Whether a person said "Bill it" for THIS restore."""
    row = _row(db, tenant_id, key)
    return row is not None and row.answered_restore == restore


def of_account(
    db: Session, tenant_id: UUID, billing_account_id: UUID
) -> list[tuple[str, str, bool]]:
    """What still waits for its invoice on one account, for any reason, as
    ``(what, why, paid)``; what a person stopped is not waiting."""
    from dotmac_money_flows.charging import charge_of
    from dotmac_money_flows.contracts import FundedChargeRefused, RatedChargeKeyV1

    rows = db.scalars(
        select(WaitingCharge)
        .where(
            WaitingCharge.tenant_id == tenant_id,
            WaitingCharge.billing_account_id == billing_account_id,
            WaitingCharge.status.in_((WaitingStatus.waiting, WaitingStatus.never)),
        )
        .order_by(WaitingCharge.since, WaitingCharge.id)
    )
    found: list[tuple[str, str, bool]] = []
    for row in rows:
        key = RatedChargeKeyV1(
            row.source_system,
            row.source_kind,
            row.source_fact_id,
            row.source_fact_version,
        )
        try:
            charge = charge_of(db, tenant_id, key)
        except (FundedChargeRefused, DocumentsRefused):  # its source is not here
            charge = None
        what = row.source_kind.replace("_", " ") if charge is None else None
        found.append(
            (what or charge.description, str(row.reason), row.held is not None)
        )
    return found


def stopped(db: Session, tenant_id: UUID, key: Any) -> bool:
    row = _row(db, tenant_id, key, lock=True)
    return row is not None and row.status == WaitingStatus.stopped


def short(db: Session, tenant_id: UUID, key: Any, said: str) -> None:
    """What was missing is there now and only money is: say how much."""
    row = _row(db, tenant_id, key, lock=True)
    if row is not None and row.status == WaitingStatus.waiting:
        row.reason = said[:400]
        db.flush()


def paid_short(db: Session, tenant_id: UUID, key: Any, left: Money | None) -> None:
    """What a paid charge is short now, or that it is covered again."""
    row = _row(db, tenant_id, key, lock=True)
    if row is None or row.status != WaitingStatus.waiting:
        return
    if left is not None:
        said = f"{left.amount} {left.currency.code} left to pay."
    elif str(row.reason).endswith("left to pay."):
        said = "covered now; it is tried again."
    else:
        return  # it says something else: what is missing for the invoice
    row.reason = f"Paid, invoice waiting: {said}"
    db.flush()


def _close(db: Session, tenant_id: UUID, key: Any, status: WaitingStatus) -> None:
    row = _row(db, tenant_id, key, lock=True)
    if row is not None and row.status in (WaitingStatus.waiting, WaitingStatus.never):
        row.held = row.held_currency = None
        _take(db, row, "charged" if status == WaitingStatus.charged else "withdraw")


def not_held(db: Session, tenant_id: UUID, key: Any) -> None:
    """Its money was let go: nothing is held for it any more."""
    row = _row(db, tenant_id, key, lock=True)
    if row is not None:
        row.held = row.held_currency = None
        db.flush()


def charged(db: Session, tenant_id: UUID, key: Any) -> None:
    """Only when there is an invoice."""
    _close(db, tenant_id, key, WaitingStatus.charged)


def withdrawn(db: Session, tenant_id: UUID, key: Any) -> None:
    _close(db, tenant_id, key, WaitingStatus.withdrawn)


def waiting_ids(db: Session, tenant_id: UUID) -> Sequence[UUID]:
    """What the run tries again: once a day each; "Try again" is at once, and a
    payment re-examines a prepaid charge itself."""
    a_day_ago = func.now() - timedelta(days=1)
    return list(
        db.scalars(
            select(WaitingCharge.id).where(
                WaitingCharge.tenant_id == tenant_id,
                WaitingCharge.status == WaitingStatus.waiting,
                or_(
                    WaitingCharge.tried_at.is_(None),
                    WaitingCharge.tried_at < a_day_ago,
                ),
            )
        )
    )


#: Why the run leaves a charge of before the switch's first day.
BEFORE_SWITCH: Final = (
    "It lies before the day charging was switched on: press Try again, or Stop."
)


def retry(
    db: Session, tenant_id: UUID, waiting_id: UUID, *, by_run: bool = False
) -> None:
    """Ask for the charge again, as it is now at its source. Run by the job or
    the task only. ``by_run``: nobody pressed, so nothing of before the switch's
    first day is asked for the first time; what was asked already still gets its
    answer and, once paid, its invoice."""
    from dotmac_money_flows.charging import (
        _taken,
        ask_for_charges,
        charge_of,
        lock_account,
    )
    from dotmac_money_flows.contracts import RatedChargeKeyV1

    job = running_job()
    seen = db.get(WaitingCharge, waiting_id)
    if job is None or seen is None or seen.tenant_id != tenant_id:
        return
    # the account first, then the row: a bank's return holds the account and
    # then wants this row
    lock_account(db, tenant_id, seen.billing_account_id)
    row = db.get(
        WaitingCharge, waiting_id, with_for_update=True, populate_existing=True
    )
    if row is None or row.status not in (WaitingStatus.waiting, WaitingStatus.never):
        return
    key = RatedChargeKeyV1(
        row.source_system,
        row.source_kind,
        row.source_fact_id,
        row.source_fact_version,
    )
    row.tried_at = func.now()
    # a paid charge is not asked a second time: its own try makes the invoice,
    # or lets the money go where the charge is no longer asked
    from dotmac_money_flows.funded_charge import is_paid, try_paid

    try_paid(db, tenant_id, key)
    charge = charge_of(db, tenant_id, key)
    if (
        charge is None
        and row.source_kind == "used_days"
        and not is_paid(db, tenant_id, key)
    ):
        from dotmac_money_flows.charging import _list_used_days

        # stays listed, with the reason that holds now, until a person stops it
        if _list_used_days(db, tenant_id, key) is not None:
            return
    if charge is None:  # no longer asked
        _take(db, row, "withdraw")
        row.reason = "No longer asked."
        db.flush()
        return
    if by_run and _taken(db, tenant_id, key) is None:
        from dotmac_money_flows.charging_switch import begun_on, may_charge

        if not may_charge(db, tenant_id, begun_on(db, tenant_id, charge)):
            row.reason = BEFORE_SWITCH
            db.flush()
            return
    context = ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=None,
        actor_id=job,
        now=db.scalar(select(func.now())),
        audience=STAFF,
    )
    ask_for_charges(context, [charge], Key("job", f"retry_charge:{row.id}"))


def retry_charge(db: Session, args: RetryArgs, context: Any) -> None:
    from dotmac_money_flows.charging_switch import reaches_real_people

    # as the run: a test copy with a live connection asks nothing and keeps
    # the charge waiting
    if reaches_real_people(db, context.tenant_id):
        return
    try:
        with db.begin_nested():
            retry(db, context.tenant_id, args.waiting_id)
    except Exception as error:
        if (code := refusal_code(error)) is None:
            raise
        # nothing to say it on: the task fails where somebody sees it
        if not failed(db, context.tenant_id, args.waiting_id, code):
            raise


def failed(db: Session, tenant_id: UUID, waiting_id: UUID, code: str) -> bool:
    """Used days listed as unpriceable that can be priced now, and asking fails:
    the reason says the cause, so that "Stop" is open again."""
    row = db.get(
        WaitingCharge, waiting_id, with_for_update=True, populate_existing=True
    )
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.status != WaitingStatus.waiting
        or row.source_kind != "used_days"
        or UNPRICED not in str(row.reason)
    ):
        return False
    # the amount and the days stay in front: a person decides on them
    what = str(row.reason).split(f" {UNPRICED}")[0]
    row.reason = f"{what}: it could not be charged ({code}). Try again, or stop it."[
        :400
    ]
    db.flush()
    return True


def refusal_code(error: Exception) -> str | None:
    """The code of a refusal; None for a passing fault (a lock, a lost line),
    which is simply tried again."""
    code = getattr(error, "code", None)
    # "conflict" is the kernel's own word for something that changed in between
    passing = isinstance(error, SQLAlchemyError) or not code or code == "conflict"
    return None if passing else str(code)


def _press(locked: Any, record: Any, value: Any, now: datetime) -> Iterable[Any]:
    from dotmac_durable_timers import enqueue_task

    from dotmac_money_flows.charging_switch import reaches_real_people

    if why := reaches_real_people(object_session(record), record.tenant_id):
        raise ConflictError(why, code="blocked")
    enqueue_task(
        object_session(record),
        tenant_id=record.tenant_id,
        task=RETRY_TASK,
        args=RetryArgs(waiting_id=record.id),
        dedupe_key=f"money_flows.retry:{record.id}:{now.isoformat()}",
    )
    return ()


#: "Bill it" bills a period that may already have an invoice the restored
#: database doesn't know. Shut until the owner has answered whether a customer
#: may get a second invoice for one period. No setting or person turns it on.
BILL_AGAIN_READY: Final = False
_BILL_AGAIN_SHUT: Final = (
    "Billing it again isn't open yet: whether a customer may get a second "
    "invoice for the same period has not been decided."
)
#: Whether a payment provider's list still waits to be read since a time. The
#: part that reads those lists answers; without it there is none to wait for.
LIST_UNREAD: list[Callable[[Session, UUID, datetime], bool]] = []


def _may_issue(db: Session, tenant_id: UUID) -> bool:
    person: Any = signed_in_person(db)
    tenant = db.get(Tenant, tenant_id)
    return (
        person is not None
        and tenant is not None
        and authorize_party(
            db, tenant=tenant, party=person, code="billing.invoice.issue"
        )
    )


def _bill_it(locked: Any, record: Any, value: Any, now: datetime) -> Iterable[Any]:
    """The answer for one restore; the ordinary retry then makes the invoice."""
    if not BILL_AGAIN_READY:
        raise ConflictError(_BILL_AGAIN_SHUT, code="blocked")
    db = object_session(record)
    assert db is not None
    if not _may_issue(db, record.tenant_id):
        raise ForbiddenError("You do not have the right to issue invoices.")
    restore = last_restore(db)
    if (
        restore is None
        or restore.confirmed_at is None
        or record.asked_restore != restore.mark
    ):
        raise ConflictError(
            "It doesn't wait because of a restore: press Try again.", code="blocked"
        )
    # what a customer paid in the lost hours must be here before the invoice
    for unread in LIST_UNREAD:
        if unread(db, record.tenant_id, restore.confirmed_at):
            raise ConflictError(
                "The payment provider's list hasn't been read to the end since "
                "the restore was confirmed.",
                code="blocked",
            )
    record.answered_restore = restore.mark
    return _press(locked, record, value, now)


def bill_it_shows(ctx: ListContext, record_id: str) -> Worked:
    """What the account holds and what came in since the backup, so that a
    person sees a payment made in the lost hours before billing."""
    from dotmac_money_flows.charging import unused_money

    row = ctx.db.get(WaitingCharge, UUID(record_id))
    restore = last_restore(ctx.db)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.billing_account_id is None
        or restore is None
        or not _may_issue(ctx.db, ctx.tenant_id)
        or not ctx.can("billing.account.read")
    ):
        return Worked()
    free = unused_money(ctx.db, ctx.tenant_id, row.billing_account_id)
    since = restore.restored_from or restore.restored_until - timedelta(days=31)
    scope = TenantScope(ctx.tenant_id)
    statement = get_account_statement(
        ctx.db,
        scope=scope,
        request=GetAccountStatementV1(
            scope,
            row.billing_account_id,
            free.currency,
            since,
            ctx.now + timedelta(days=1),
        ),
    )
    rows = [("Unused money now", "", f"{free.currency.code} {free.amount:,}")]
    for line in statement.lines:
        came = max(
            line.delta.available_credit.amount + line.delta.prepaid_funding.amount,
            -line.delta.receivable.amount,
        )
        if came > 0:
            rows.append(
                (
                    line.group_kind.replace("_", " ").replace(".", " "),
                    company_day(ctx.db, ctx.tenant_id, line.occurred_at).isoformat(),
                    f"{free.currency.code} {came:,}",
                )
            )
    return Worked(
        columns=("Since the backup", "Day", "Amount"),
        rows=tuple(rows),
        compared=False,
    )


def _not_invoiced(_locked: Any, record: Any, _act: Any, now: datetime) -> tuple:
    """Under the command's lock: a charge with its invoice already, its row not
    yet moved, is not stopped; nor are used days that can be priced after all."""
    from dotmac_money_flows.charging import _billed, charge_of
    from dotmac_money_flows.contracts import RatedChargeKeyV1

    db = object_session(record)
    assert db is not None
    key = RatedChargeKeyV1(
        record.source_system,
        record.source_kind,
        record.source_fact_id,
        record.source_fact_version,
    )
    if _billed(db, TenantScope(record.tenant_id), key) is not None:
        raise ConflictError("It has been invoiced.", code="blocked")
    # what could not be priced may be priceable now (a pause has ended)
    if (
        record.source_kind == "used_days"
        and UNPRICED in str(record.reason)
        and charge_of(db, record.tenant_id, key) is not None
    ):
        raise ConflictError("It can be charged now: press Try again.", code="blocked")
    if record.source_kind != "used_days":
        _keep_it_asked(db, record.tenant_id, key)
    _give_back_paid(db, record.tenant_id, key, now)
    return ()


def _keep_it_asked(db: Session, tenant_id: UUID, key: Any) -> None:
    from dotmac_money_flows.charging import stop_would_end_billing

    if stop_would_end_billing(db, tenant_id, key):
        raise ConflictError(
            "It is for a service still running: end the service first.",
            code="blocked",
        )


def _give_back_paid(db: Session, tenant_id: UUID, key: Any, now: datetime) -> None:
    """Paid and no invoice yet: stopping also gives the money back, the way
    "stop asking" does, or it would stay held for ever."""
    from dotmac_money_flows import funded_charge, stop_asking

    paid = db.scalar(
        select(funded_charge.FundedChargeInstance).where(
            funded_charge.FundedChargeInstance.tenant_id == tenant_id,
            funded_charge.FundedChargeInstance.charge_ref
            == funded_charge.charge_ref_for(key),
            funded_charge.FundedChargeInstance.paid_from.is_not(None),
        )
    )
    if paid is not None:
        stop_asking.press(None, paid, None, now)


def wire(module: Any) -> None:
    actions_of(
        WaitingCharge,
        module=module,
        steps={
            "try_again": Step(rule=_press),
            # not drawn, and no preview, while it always refuses
            "bill_it": Step(
                rule=_bill_it,
                offered=lambda ctx: (
                    BILL_AGAIN_READY and last_restore(ctx.db) is not None
                ),
            ),
            "stop": Step(rule=_not_invoiced),
        },
    )
