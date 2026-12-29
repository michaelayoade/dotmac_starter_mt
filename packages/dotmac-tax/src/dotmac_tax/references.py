"""What tax asks of whoever gets payment references, without importing it."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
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
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.models import TaxPayment

REFERENCE_POINT: Final = "tax.references"
_CANT_BE_READ: Final = (
    "Payments can't be read: it was left out with its records, so a reference "
    "may be open and nothing is recorded by hand until it is back."
)
#: Only ``waiting``, and asked also while Payments is off: money may have been
#: sent already.
OPEN_POINT: Final = "tax.open_references"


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
    """``make(ctx, **wanted)`` and ``waiting(db, tenant_id, kind, ids)``."""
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


def waiting_references(
    db: Session, tenant_id: UUID, return_ids: list[UUID]
) -> list[Any]:
    """Asked for and not yet booked, cancelled or failed."""
    found = asked()
    if found is None:
        # off and never used here: it holds no reference
        if is_absent("payments"):
            if "payments" not in never_on():
                raise ConflictError(
                    "Switch Payments on to pay: a reference may be open.",
                    code="blocked",
                )
        elif left_out_holding(db, "payments"):
            raise ConflictError(_CANT_BE_READ, code="blocked")
        elif _payments_runs():
            raise ConflictError(_CANT_BE_ASKED, code="blocked")
        return []
    open_ = list(found.waiting(db, tenant_id, "tax.return", return_ids))
    if not open_:
        return []
    # one noted by hand under its number is no longer waited for
    recorded = set(
        db.scalars(
            select(TaxPayment.reference).where(
                TaxPayment.tenant_id == tenant_id,
                TaxPayment.return_id.in_(return_ids),
                TaxPayment.status == "recorded",
            )
        )
    )
    return [x for x in open_ if (x.number or x.order_id) not in recorded]


def waiting_tax(db: Session, tenant_id: UUID, return_ids: list[UUID]) -> Any:
    """Tax already asked to be paid by reference and not yet paid."""
    from decimal import Decimal

    return sum(
        (
            Decimal(x.detail.get("tax", "0"))
            for x in waiting_references(db, tenant_id, return_ids)
        ),
        Decimal(0),
    )


class _PaidByReference:
    """How a paid reference for a tax return is booked."""

    kind = "tax.return"

    def paid(self, ctx: Any, row: Any, on: Any) -> None:
        # the payments import the manifest, which imports this module
        from dotmac_tax.payments import paid_by_reference

        paid_by_reference(ctx, row, on)


PAID_BY_REFERENCE: Final = Partner("tax_return", _PaidByReference())


BOOK_TASK: Final = "tax:book_reference"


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
    """Ask about waiting tax references; each paid one is queued to be booked
    in a save of its own, one straight after the other."""
    from dotmac_durable_timers import enqueue_task

    # the payments import this module
    from dotmac_tax.payments import note_again

    note_again(session, scope.tenant_id, datetime.now(UTC))
    found = references()
    made = 0
    if found is not None:
        ctx = _ctx(session, scope.tenant_id)
        for one in found.due(session, scope.tenant_id, "tax.return", ctx.now):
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
                    dedupe_key=f"tax.book:{one}",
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
    "OPEN_POINT",
    "PAID_BY_REFERENCE",
    "REFERENCE_POINT",
    "BookReference",
    "ask_references_job",
    "book_reference",
    "references",
    "waiting_references",
    "waiting_tax",
]
