"""Payroll's deductions paid by a provider's reference, without importing
payments.

One open reference per account, receiver and currency. The reference shows sums
for a deduction, never a person, a run or a staff number. A job books only what
the provider itself reports as paid, for exactly that amount; the record is
payroll's "record what was paid".
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
    is_absent,
    loaded_modules,
)
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.module_choice import left_out_holding, never_on
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_payroll import service
from dotmac_payroll.models import PayrollLiability, PayrollPayment
from dotmac_payroll.pay import Refused

REFERENCE_POINT: Final = "payroll.references"
_CANT_BE_READ: Final = (
    "Payments can't be read: it was left out with its records, so a reference "
    "may be open and nothing is recorded by hand until it is back."
)
#: Only ``waiting``, and asked also while Payments is off: money may have been
#: sent already.
OPEN_POINT: Final = "payroll.open_references"
KIND: Final = "payroll.statutory"
RIGHT: Final = "payroll.statutory.pay"
#: Whoever may see sums of pay.
SEEN_BY: Final = "payroll.run.read"
BOOK_TASK: Final = "payroll:book_reference"

_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
    LedgerRefusal,
)


#: Payments is here and gives no reader: never read as nothing open.
_CANT_BE_ASKED: Final = (
    "Payments can't be asked which references are open, so nothing is recorded "
    "by hand until it can."
)


def _payments_runs() -> bool:
    try:
        return "payments" in loaded_modules().codes
    except ContributionError:
        return False


def references() -> Any:
    """``waiting``, ``due``, ``work`` and ``book``, where payments are kept."""
    try:
        entries = active_contributions(REFERENCE_POINT)
    except ContributionError:
        return None
    for entry in entries:
        if isinstance(entry, Partner):
            return entry.target
    return None


def asked() -> Any:
    """``waiting`` of where payments are kept, switched off or not."""
    try:
        entries = active_contributions(OPEN_POINT)
    except ContributionError:
        return None
    for entry in entries:
        if isinstance(entry, Partner):
            return entry.target
    return None


def _subject_id(tenant_id: UUID, account: str, receiver: str, currency: str) -> UUID:
    return uuid5(tenant_id, json.dumps([account, receiver, currency]))


def open_reference(
    db: Session, tenant_id: UUID, account: str, receiver: str, currency: str
) -> str | None:
    """The number of a reference still to be paid or booked, or None. One that
    was paid another amount is recorded by hand, so it holds nothing back.
    Refused where Payments is here and can't be asked."""
    found = asked()
    if found is None:
        # off and never used here: it holds no reference
        if is_absent("payments"):
            if "payments" not in never_on():
                raise Refused("Switch Payments on to pay: a reference may be open.")
        elif left_out_holding(db, "payments"):
            raise Refused(_CANT_BE_READ)
        elif _payments_runs():
            raise Refused(_CANT_BE_ASKED)
        return None
    subject = _subject_id(tenant_id, account, receiver, currency)
    for row in found.waiting(db, tenant_id, KIND, [subject]):
        if row.status == "waiting" or not row.amount_differs:
            return str(row.number or row.order_id)
    return None


def _unused(
    db: Session, tenant_id: UUID, account: str, receiver: str, currency: str
) -> Decimal:
    """Money left on earlier payments, which is used before more is sent."""
    return db.scalar(
        select(func.coalesce(func.sum(PayrollPayment.unused), 0)).where(
            PayrollPayment.tenant_id == tenant_id,
            PayrollPayment.status == "recorded",
            PayrollPayment.account_ref == account,
            PayrollPayment.beneficiary_ref == receiver,
            PayrollPayment.currency_code == currency,
        )
    ) or Decimal(0)


class _Statutory:
    """What payments asks of payroll."""

    kind = KIND
    seen_by = SEEN_BY

    def owed(self, ctx: ListContext) -> list[tuple[str, str]]:
        # the screens import the manifest, which imports this module
        from dotmac_payroll.payment_actions import _due

        if not ctx.can(RIGHT):
            return []
        return [
            (
                choice,
                f"{receiver} · {account} · {sum(m[3] for m in months)} {code}, "
                f"{months[0][1]} to {max(m[2] for m in months)}",
            )
            for choice, (account, receiver, code, months) in _due(ctx).items()
            if open_reference(ctx.db, ctx.tenant_id, account, receiver, code) is None
        ]

    def accounts(self, ctx: ListContext) -> list[tuple[str, str]]:
        from dotmac_payroll.payment_actions import bank_accounts

        return bank_accounts(ctx)

    def wanted(
        self,
        ctx: ListContext,
        choice: str,
        amount: Decimal,
        bank_account_id: UUID,
    ) -> Mapping[str, Any]:
        from dotmac_payroll import settlement_books
        from dotmac_payroll.payment_actions import _due

        if not ctx.can(RIGHT):
            raise ForbiddenError("You do not have the right to pay deductions.")
        group = _due(ctx).get(choice)
        if group is None:
            raise ConflictError("Choose what is paid.", code="blocked")
        account, receiver, currency, _ = group
        # two people asking at once, or one recording by hand, take turns
        held = ctx.db.execute(
            select(PayrollLiability.id, PayrollLiability.minor_units)
            .where(
                PayrollLiability.tenant_id == ctx.tenant_id,
                PayrollLiability.liability_account_ref == account,
                PayrollLiability.beneficiary_ref == receiver,
                PayrollLiability.currency_code == currency,
            )
            .order_by(PayrollLiability.id)
            .with_for_update()
        ).all()
        number = open_reference(ctx.db, ctx.tenant_id, account, receiver, currency)
        if number is not None:
            raise ConflictError(f"Reference {number} is open.", code="blocked")
        # what is owed, asked again now that the rows are held
        group = _due(ctx).get(choice)
        still = (
            sum((m[3] for m in group[3]), Decimal(0)) if group else Decimal(0)
        ) - _unused(ctx.db, ctx.tenant_id, account, receiver, currency)
        minor_units = held[0][1]
        if not 0 < amount <= still or amount != round(amount, minor_units):
            raise ConflictError(
                f"Say an amount up to {max(still, Decimal(0))}.", code="blocked"
            )
        try:
            settlement_books._account(ctx.db, ctx.tenant_id, bank_account_id, currency)
        except _REFUSALS as exc:
            raise ConflictError(str(exc), code="blocked") from exc
        return {
            "subject_id": _subject_id(ctx.tenant_id, account, receiver, currency),
            "title": f"{receiver} · {account}"[:200],
            # our ledger account is nobody else's business
            "outward": f"Payroll deductions: {receiver}"[:200],
            "detail": {
                "account_ref": account,
                "beneficiary_ref": receiver,
                "bank_account": str(bank_account_id),
            },
            "amount": amount,
            "currency": currency,
            "minor_units": minor_units,
        }

    def paid(self, ctx: Any, row: Any, on: date) -> str | None:
        """A reference was paid: booked as a payment recorded by hand is."""
        from dotmac_payroll import settlement_books

        try:
            unused = settlement_books.record_by_reference(ctx, row, on)
        except _REFUSALS as exc:
            raise ConflictError(str(exc), code="blocked") from exc
        if not unused:
            return None
        return (
            f"{unused} {row.currency_code} more was paid than was owed; it is "
            "unused on the payroll payment."
        )


PAID_BY_REFERENCE: Final = Partner("payroll_statutory", _Statutory())


class BookReference(BaseModel):
    reference_id: UUID


def _ctx(db: Session, tenant_id: UUID) -> ListContext:
    return ListContext(
        db,
        tenant_id,
        None,
        running_job() or "",
        datetime.now(UTC),
        audience=STAFF,
    )


def ask_references_job(session: Session, scope: Any, run_context: Any) -> Any:
    """Ask about waiting references; each paid one is booked in a save of its
    own."""
    from dotmac_durable_timers import enqueue_task

    found = references()
    made = 0
    if found is not None:
        ctx = _ctx(session, scope.tenant_id)
        for one in found.due(session, scope.tenant_id, KIND, ctx.now):
            try:
                with conflict_savepoint(session):
                    paid = found.work(ctx, one)
            except (BadRequestError, ConflictError, ForbiddenError, NotFoundError):
                continue  # this one waits; the others are still asked
            made += 1
            if paid:
                enqueue_task(
                    session,
                    tenant_id=scope.tenant_id,
                    task=BOOK_TASK,
                    args=BookReference(reference_id=one),
                    dedupe_key=f"payroll.book:{one}",
                )
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"asked {made}", counters={"asked": made})


def book_reference(db: Session, args: BookReference, context: Any) -> None:
    found = references()
    if found is None or context.tenant_id is None or running_job() is None:
        raise RuntimeError("this task is started by the job runner only")
    found.book(_ctx(db, context.tenant_id), args.reference_id)


__all__ = [
    "BOOK_TASK",
    "KIND",
    "OPEN_POINT",
    "PAID_BY_REFERENCE",
    "REFERENCE_POINT",
    "BookReference",
    "ask_references_job",
    "book_reference",
    "open_reference",
    "references",
]
