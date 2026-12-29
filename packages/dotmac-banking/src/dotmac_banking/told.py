"""Money another module says left an account.

Whoever may record that payment needs no right to match: the paying module asks
in its own save, and this module notes the money in a task of its own, under
its own rights. Matching it with a statement line stays with who may match.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.web_surfaces import STAFF
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.contracts import CashObservationInput, StatementLineDirection
from dotmac_banking.models import CashAccountObservation

OUT_TASK: Final = "banking:note_money_out"
BACK_TASK: Final = "banking:note_money_back"
TAKEN_BACK_TASK: Final = "banking:note_money_taken_back"


class MoneyOut(BaseModel):
    account_id: UUID
    day: date
    amount: Decimal
    currency: str
    minor_units: int
    ref: str
    words: str
    #: The money came in: a return.
    incoming: bool = False
    #: The payment's own reference, as the bank's line will show it.
    reference: str = ""
    #: The bank file it was in, so that one bank line can cover them all.
    batch: str = ""


class MoneyTakenBack(BaseModel):
    ref: str
    day: date
    reason: str
    #: Whether the money left the account, as said; ``None``: nobody said.
    left: bool | None = None


class MoneyBack(BaseModel):
    ref: str
    reason: str


class NotNotedYet(RuntimeError):
    """The money out is not noted yet, so it can't be taken back: try again."""


def noted(db: Session, tenant_id: UUID, ref: str) -> Any:
    return db.scalar(
        select(CashAccountObservation).where(
            CashAccountObservation.tenant_id == tenant_id,
            CashAccountObservation.source_ref == ref,
        )
    )


def _ctx(db: Session, context: Any) -> ListContext:
    job = running_job()
    if context.tenant_id is None or job is None:
        raise RuntimeError("this task is started by the job runner only")
    return ListContext(
        db, context.tenant_id, None, job, datetime.now(UTC), audience=STAFF
    )


def note_money_out(db: Session, args: MoneyOut, context: Any) -> None:
    # the commands import the manifest, which imports this module
    from dotmac_banking.commands import record_cash_observation

    ctx = _ctx(db, context)
    if noted(db, ctx.tenant_id, args.ref) is not None:
        return
    value = CashObservationInput(
        account_id=args.account_id,
        effective_on=args.day,
        direction=(
            StatementLineDirection.CREDIT
            if args.incoming
            else StatementLineDirection.DEBIT
        ),
        amount=Money(args.amount, Currency(args.currency, args.minor_units)),
        source_ref=args.ref,
        source_version="1",
        evidence_ref=args.batch or args.ref,
        description=args.words[:500],
        reference=(args.reference or args.ref)[-200:],
    )
    record_cash_observation(ctx, value, key=Key("job", args.ref))


def note_money_back(db: Session, args: MoneyBack, context: Any) -> None:
    from dotmac_banking.commands import withdraw_cash_observation

    ctx = _ctx(db, context)
    found = noted(db, ctx.tenant_id, args.ref)
    if found is None:
        raise NotNotedYet(args.ref)
    if found.status == "standing":
        withdraw_cash_observation(
            ctx, found.id, reason=args.reason, key=Key("job", f"back:{args.ref}")
        )


def note_money_taken_back(db: Session, args: MoneyTakenBack, context: Any) -> None:
    """A payment was taken back. Where the money left (the person says so, a
    line is matched with it, an approved reconciliation counted it, or, with
    nobody asked, an open line of that amount is near) it came back: that is
    noted coming in, and what stands stays. Else the note is withdrawn. A note
    still waiting to be written is waited for."""
    from dotmac_banking.commands import (
        record_cash_observation,
        withdraw_cash_observation,
    )
    from dotmac_banking.paid_out import line_near, note_held

    ctx = _ctx(db, context)
    found = noted(db, ctx.tenant_id, args.ref)
    if found is None:
        raise NotNotedYet(args.ref)
    if found.status != "standing":
        return
    # asked first: it takes the account's lock, then the note's
    held = note_held(db, ctx.tenant_id, args.ref)
    left = bool(args.left) or held is not None
    if not left and args.left is None:
        left = line_near(db, found)
    if not left:
        withdraw_cash_observation(
            ctx, found.id, reason=args.reason, key=Key("job", f"back:{args.ref}")
        )
        return
    # the other way round from the note: money out came in again, money in left
    back = f"{args.ref}:back"
    if noted(db, ctx.tenant_id, back) is not None:
        return
    value = CashObservationInput(
        account_id=found.account_id,
        effective_on=max(args.day, found.effective_on),
        direction=(
            StatementLineDirection.DEBIT
            if found.direction == StatementLineDirection.CREDIT
            else StatementLineDirection.CREDIT
        ),
        amount=Money(found.amount, Currency(found.currency_code, found.minor_units)),
        source_ref=back,
        source_version="1",
        evidence_ref=back,
        description=found.description,
        reference=found.reference,
    )
    record_cash_observation(ctx, value, key=Key("job", back))


__all__ = [
    "BACK_TASK",
    "OUT_TASK",
    "TAKEN_BACK_TASK",
    "MoneyBack",
    "MoneyOut",
    "MoneyTakenBack",
    "NotNotedYet",
    "note_money_back",
    "note_money_out",
    "note_money_taken_back",
    "noted",
]
