"""What is said by hand on a paid-out loan, as commands: none moves a status.
A repayment books in the same save as it is recorded. A telling by hand of a
take-back of pay (D-1517), and its taking back, are a person's only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.commands import Command, Key, run_command
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_payroll import books, pay
from dotmac_payroll.manifest import module
from dotmac_payroll.records import Loan, LoanRepayment, PayToldByHand

REPAY_NAME: Final = "payroll.loan.repay"
TOLD_NAME: Final = "payroll.loan.told_by_hand"
TOLD_BACK_NAME: Final = "payroll.loan.take_back_told"


@dataclass(frozen=True)
class Repaid:
    #: The repayment this press makes.
    record_id: UUID
    loan_id: UUID
    principal: Decimal
    interest: Decimal
    reference: str


def _find(db: Session, tenant_id: UUID, value: Repaid) -> dict[type, Any]:
    found = db.scalar(
        select(Loan.id).where(Loan.tenant_id == tenant_id, Loan.id == value.loan_id)
    )
    if found is None:
        raise NotFoundError("The loan is not there.")
    return {Loan: [found]}


def _rule(locked: Any, value: Repaid, now: datetime) -> Sequence[Any]:
    (loan,) = locked.all(Loan)
    db = object_session(loan)
    assert db is not None
    return (
        pay.repay_by_hand(
            db,
            tenant_id=locked.tenant_id,
            actor=UUID(locked.actor_id),
            loan_id=value.loan_id,
            principal=value.principal,
            interest=value.interest,
            reference=value.reference,
            row_id=value.record_id,
        ),
    )


REPAY: Final = Command(
    name=REPAY_NAME,
    module=module,
    permission="payroll.loan.pay",
    action=REPAY_NAME,
    record=LoanRepayment,
    find=_find,
    rule=_rule,
    writes=(LoanRepayment,),
    stamp=lambda row: (str(row.recorded_by), row.recorded_at),
    owner_repeats=True,
    then=True,
)


@dataclass(frozen=True)
class Told:
    #: The note this press makes.
    record_id: UUID
    loan_id: UUID
    day: date
    how: str


@dataclass(frozen=True)
class ToldBack:
    record_id: UUID
    loan_id: UUID
    reason: str


def _tell_rule(locked: Any, value: Told, now: datetime) -> Sequence[Any]:
    (loan,) = locked.all(Loan)
    db = object_session(loan)
    assert db is not None
    return (
        pay.note_told_by_hand(
            db,
            tenant_id=locked.tenant_id,
            actor=UUID(locked.actor_id),
            loan_id=value.loan_id,
            day=value.day,
            how=value.how,
            row_id=value.record_id,
        ),
    )


def _tell_back_rule(locked: Any, value: ToldBack, now: datetime) -> Sequence[Any]:
    (loan,) = locked.all(Loan)
    db = object_session(loan)
    assert db is not None
    return (
        pay.take_back_told_by_hand(
            db,
            tenant_id=locked.tenant_id,
            actor=UUID(locked.actor_id),
            loan_id=value.loan_id,
            reason=value.reason,
            row_id=value.record_id,
        ),
    )


TOLD: Final = Command(
    name=TOLD_NAME,
    module=module,
    # who approves the take-back (T1)
    permission="payroll.loan.approve",
    action=TOLD_NAME,
    record=PayToldByHand,
    find=_find,
    rule=_tell_rule,
    writes=(PayToldByHand,),
    stamp=lambda row: (str(row.said_by), row.said_at),
    owner_repeats=True,
    # by a person's own press: never a job, a schedule or a rule (T4)
    person_only=True,
)
TOLD_BACK: Final = Command(
    name=TOLD_BACK_NAME,
    module=module,
    # who approves the take-back (T1)
    permission="payroll.loan.approve",
    action=TOLD_BACK_NAME,
    record=PayToldByHand,
    find=_find,
    rule=_tell_back_rule,
    writes=(PayToldByHand,),
    stamp=lambda row: (str(row.said_by), row.said_at),
    owner_repeats=True,
    # by a person's own press: never a job, a schedule or a rule (T4)
    person_only=True,
)


def _run(ctx: ListContext, command: Command, value: Any) -> None:
    try:
        run_command(ctx, command, value, Key("form", ctx.key))
    except pay.Refused as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def tell_by_hand(ctx: ListContext, loan_id: UUID, *, day: date, how: str) -> None:
    value = Told(uuid5(loan_id, f"told:{ctx.key}"), loan_id, day, how)
    _run(ctx, TOLD, value)


def take_back_telling(ctx: ListContext, loan_id: UUID, *, reason: str) -> None:
    value = ToldBack(uuid5(loan_id, f"told_back:{ctx.key}"), loan_id, reason)
    _run(ctx, TOLD_BACK, value)


def repay(
    ctx: ListContext,
    loan_id: UUID,
    *,
    principal: Decimal,
    interest: Decimal,
    reference: str,
) -> None:
    value = Repaid(
        uuid5(loan_id, f"repay:{ctx.key}"), loan_id, principal, interest, reference
    )
    try:
        with books.kept_back() as entries:
            run_command(
                ctx,
                REPAY,
                value,
                Key("form", ctx.key),
                then=partial(books.write_kept, entries),
            )
    except LedgerRefusal as exc:
        raise ConflictError(str(exc), code="blocked") from exc


__all__ = [
    "REPAY",
    "REPAY_NAME",
    "TOLD",
    "TOLD_BACK",
    "repay",
    "take_back_telling",
    "tell_by_hand",
]
