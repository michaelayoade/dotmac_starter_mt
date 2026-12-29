"""A credit note that waits for the tax register.

Money the provider takes back, or a prepaid payment that bounces, happens
whether tax is switched on or not. The money and the paid period are recorded at
once, so service follows its ordinary rule; only the credit note waits, with its
reason, on the exceptions page. A job writes it by billing's own command when
something keeps the register again. A person's void or credit note is refused
instead (`tax_back`).

The road that takes money back calls `kept` before it writes its credit note:
true, and it writes none and leaves the invoice open until the job has.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import ALREADY_DONE, DONE, Key, run_command
from dotmac_kernel.contributions import missing_parts
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models, tax_back

WAITS: Final = (
    "Tax is switched off, so nothing keeps the tax register: the credit note is "
    "not written yet."
)
_LOG: Final = logging.getLogger(__name__)


def kept(
    db: Session,
    *,
    scope: Any,
    invoice: Any,
    amount: Decimal,
    reason: str,
    source_ref: str,
    at: datetime,
) -> bool:
    """Keeps the credit note of ``invoice`` for later where it can't be written
    now; false where it can, and the caller writes it. The same ``source_ref``
    twice is one wait (the caller's own idempotency)."""
    if not isinstance(scope, TenantScope):
        return False
    if not tax_back.register_missing(db, scope, invoice):
        return False
    db.add(
        models.CreditWait(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            billing_account_id=invoice.billing_account_id,
            document_id=invoice.id,
            amount=amount,
            currency=invoice.currency,
            minor_units=invoice.minor_units,
            reason=reason[:500],
            held_because=WAITS,
            source_ref=source_ref,
            recorded_at=at,
        )
    )
    db.flush()
    return True


def waiting_amount(db: Session, tenant_id: UUID, document_id: UUID) -> Decimal:
    """What is to be credited and isn't yet: not paid, though no note says so."""
    wait = models.CreditWait
    total = db.scalar(
        select(func.coalesce(func.sum(wait.amount), 0)).where(
            wait.tenant_id == tenant_id,
            wait.document_id == document_id,
            wait.ended_at.is_(None),
        )
    )
    return Decimal(total or 0)


def _write(db: Session, tenant_id: UUID, wait_id: UUID, job: str, now: Any) -> None:
    from dotmac_billing import money_back, service
    from dotmac_billing.money_buttons import NUMBERING
    from dotmac_billing.money_commands import (
        BillingPorts,
        CreditInvoice,
        billing_commands,
    )

    wait = db.get(models.CreditWait, wait_id)
    if wait is None or wait.tenant_id != tenant_id or wait.ended_at is not None:
        return
    scope = TenantScope(tenant_id)
    invoice = service._one(
        db,
        scope=scope,
        model=service._models(scope).document,
        row_id=wait.document_id,
    )
    event = service._models(scope).event
    voided = db.scalar(
        select(event.id)
        .where(
            event.tenant_id == tenant_id,
            event.document_id == invoice.id,
            event.event_kind == "voided",
        )
        .limit(1)
    )
    # a voided invoice takes no note; somebody may have credited it meanwhile
    amount = (
        Decimal(0)
        if voided is not None
        else min(wait.amount, money_back.credit_left(db, scope, invoice))
    )
    if amount > 0:
        ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
        answer = run_command(
            ListContext(
                db=db,
                tenant_id=tenant_id,
                actor=None,
                actor_id=job,
                now=now,
                audience=STAFF,
            ),
            billing_commands(ports)["billing.invoice.credit"],
            CreditInvoice(
                invoice.id,
                Money.of(amount, currency(wait.currency)),
                occurred_at=now,
                source_ref=f"credit_wait:{wait.id}",
                reason=wait.reason,
                actor_ref=job,
            ),
            Key("job", f"credit_wait:{wait.id}"),
        )
        if answer.outcome not in (DONE, ALREADY_DONE):
            return
        wait.credit_note_id = answer.record_id
    wait.ended_at = now
    db.flush()


def _paid_times(
    sessions: Any, tenant_id: UUID, now: Any, counted: dict[str, int]
) -> None:
    """The paid days a bounce left waiting, once whoever knows is back."""
    from dotmac_billing import money_back

    if missing_parts(money_back.IN_USE_FROM_POINT):
        return
    wait = models.PaidTimeWait
    with sessions.transaction() as db:
        ids = list(
            db.scalars(
                select(wait.id)
                .where(wait.tenant_id == tenant_id, wait.ended_at.is_(None))
                .order_by(wait.recorded_at, wait.id)
            )
        )
    for wait_id in ids:
        try:
            with sessions.transaction() as db:
                if money_back.record_waiting_paid_time(db, tenant_id, wait_id, now):
                    counted["paid_time"] = counted.get("paid_time", 0) + 1
        except Exception:  # it stays listed; the others go on
            _LOG.exception("a waiting paid time was not written")
            counted["failed"] += 1


def credit_waits_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Writes the credit notes that waited, once the register answers. One
    invoice's fault stays its own and is kept on its row."""
    tenant_id, job = context.tenant_id, running_job()
    if tenant_id is None or job is None:
        raise RuntimeError("this run is started by the job runner only")
    counted = {"written": 0, "waiting": 0, "failed": 0}
    wait = models.CreditWait
    _paid_times(sessions, tenant_id, context.scheduled_for, counted)
    with sessions.transaction() as db:
        ids = list(
            db.scalars(
                select(wait.id)
                .where(wait.tenant_id == tenant_id, wait.ended_at.is_(None))
                .order_by(wait.recorded_at, wait.id)
            )
        )
    if not tax_back.register_answers():
        counted["waiting"] = len(ids)
        return JobOutcome(counters=counted)
    for wait_id in ids:
        try:
            with sessions.transaction() as db:
                _write(db, tenant_id, wait_id, job, context.scheduled_for)
            counted["written"] += 1
        except Exception as error:  # kept on the row; the others go on
            _LOG.exception("a waiting credit note was not written")
            counted["failed"] += 1
            with sessions.transaction() as db:
                row = db.get(wait, wait_id)
                if row is not None and row.ended_at is None:
                    row.held_because = str(
                        getattr(error, "code", type(error).__name__)
                    )[:300]
    return JobOutcome(counters=counted)


__all__ = ["WAITS", "credit_waits_job", "kept", "waiting_amount"]
