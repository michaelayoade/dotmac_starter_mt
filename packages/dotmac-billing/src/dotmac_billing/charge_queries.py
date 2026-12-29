"""What was billed for one charge, found by the identity its source gave it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.money import Money
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.money_back import (
    NEVER_IN_USE,
    _credited,
    _in_use_from,
    credited_lines,
)
from dotmac_billing.service import (
    _decode_tax_evidence,
    _models,
    _money,
    _one,
    _where_scope,
)


@dataclass(frozen=True, slots=True)
class BilledChargeV1:
    """One accepted charge and the invoice that carries it."""

    obligation_id: UUID
    billing_account_id: UUID
    contract_line_ref: str
    contract_version: str
    price_version_id: str
    pre_tax_amount: Money
    total_amount: Money
    period_starts_at: datetime | None
    period_ends_at: datetime | None
    invoice_id: UUID | None
    voided: bool
    #: Credit notes take off everything the invoice, or this line of it, asked.
    credited_in_full: bool
    #: Credited in full because the money that paid it never came in, not by a
    #: person's credit note.
    money_went_back: bool = False
    #: The part of this charge whose money never came in, with and without tax;
    #: None where none did, or the invoice has other lines too.
    went_back: Money | None = None
    went_back_pre_tax: Money | None = None
    #: All that went back from an invoice of several lines, where this line's
    #: part can't be known: a person decides.
    went_back_unclear: Money | None = None
    #: With it: the invoice, the amount and the other credit notes, for a person.
    went_back_words: str = ""
    #: The billed period's end before any refund or bounce shortened it.
    original_ends_at: datetime | None = None
    #: After money left the invoice: the days before this one are settled
    #: (paid, asked as used days, or given), so nothing bills them again.
    settled_until: datetime | None = None
    #: When money last went back from the invoice (bounced, taken back).
    bounced_at: datetime | None = None
    #: The invoice line of this charge: what a credit names.
    line_id: UUID | None = None
    invoice_number: str | None = None
    #: Who credited the invoice last, why and when; only when credited in full.
    credited_by: str | None = None
    credited_why: str | None = None
    credited_at: datetime | None = None


def get_billed_charge(
    db: Session,
    *,
    scope: Scope,
    source_system: str,
    source_kind: str,
    source_fact_id: str,
    source_fact_version: str,
) -> BilledChargeV1 | None:
    plane = _models(scope)
    charges = select(plane.obligation).where(
        plane.obligation.source_system == source_system,
        plane.obligation.source_kind == source_kind,
        plane.obligation.source_fact_id == source_fact_id,
        plane.obligation.source_fact_version == source_fact_version,
    )
    charge = db.execute(
        _where_scope(charges, scope, plane.obligation)
    ).scalar_one_or_none()
    if charge is None:
        return None
    invoices = (
        select(plane.document)
        .join(plane.line, plane.line.document_id == plane.document.id)
        .where(
            plane.line.obligation_id == charge.id,
            plane.document.document_kind == "invoice",
            plane.document.issued_at.is_not(None),
        )
        .limit(1)
    )
    invoice = db.execute(
        _where_scope(invoices, scope, plane.document)
    ).scalar_one_or_none()
    voided = credited = False
    line = None
    if invoice is not None:
        events = select(plane.event.id).where(
            plane.event.document_id == invoice.id, plane.event.event_kind == "voided"
        )
        voided = (
            db.execute(_where_scope(events, scope, plane.event)).first() is not None
        )
        lines = select(plane.line).where(
            plane.line.document_id == invoice.id,
            plane.line.obligation_id == charge.id,
        )
        line = db.execute(_where_scope(lines, scope, plane.line)).scalars().first()
        credited = _credited(db, scope, invoice.id)[0] >= invoice.grand_total
        if line is not None:
            off = credited_lines(db, scope, invoice.id).get(line.id)
            credited = credited or (off is not None and off[0] >= line.total_amount)

    ends = charge.period_end
    settled = bounced_at = None
    if invoice is not None and ends is not None and isinstance(scope, TenantScope):
        # A refund may have shortened the paid period.
        shorter, last_at = db.execute(
            select(
                func.min(models.PaidTimeChange.paid_until),
                func.max(models.PaidTimeChange.recorded_at),
            ).where(
                models.PaidTimeChange.tenant_id == scope.tenant_id,
                models.PaidTimeChange.document_id == invoice.id,
                models.PaidTimeChange.period_start == charge.period_start,
            )
        ).one()
        bounced_at = db.scalar(
            select(func.max(models.BouncedMoney.recorded_at)).where(
                models.BouncedMoney.tenant_id == scope.tenant_id,
                models.BouncedMoney.document_id == invoice.id,
            )
        )
        if last_at is not None:
            zone = ZoneInfo(invoice.timezone)
            day = datetime.combine(last_at.astimezone(zone).date(), time.min, zone)
            settled = min(max(day, charge.period_start), ends)
        ends = ends if shorter is None else min(ends, shorter)

    def money(amount: object) -> Money:
        return _money(amount, charge.currency, charge.minor_units)

    last = None
    if invoice is not None and credited:
        last = _last_credit(db, scope, invoice.id)
    went_back = False
    if last is not None and isinstance(scope, TenantScope):
        went_back = (
            db.scalar(
                select(models.BouncedMoney.id)
                .where(
                    models.BouncedMoney.tenant_id == scope.tenant_id,
                    models.BouncedMoney.credit_note_id == last.document_id,
                )
                .limit(1)
            )
            is not None
        )
        # its note waited for the tax register: written later, by the job
        went_back = went_back or (
            db.scalar(
                select(models.CreditWait.id)
                .where(
                    models.CreditWait.tenant_id == scope.tenant_id,
                    models.CreditWait.credit_note_id == last.document_id,
                )
                .limit(1)
            )
            is not None
        )
    part = part_pre_tax = None
    unclear = None
    words = ""
    if line is not None and isinstance(scope, TenantScope):
        gone, unknown = _gone(db, scope, invoice.id, line)
        unclear = money(unknown) if unknown else None
        if unknown:
            words = _words(db, scope, invoice, money(unknown))
        if gone and charge.total_amount:
            part = money(gone)
            part_pre_tax = money(
                (gone * charge.pre_tax_amount / charge.total_amount).quantize(
                    Decimal(1).scaleb(-charge.minor_units), ROUND_HALF_UP
                )
            )
    return BilledChargeV1(
        went_back=part,
        went_back_pre_tax=part_pre_tax,
        went_back_unclear=unclear,
        went_back_words=words,
        original_ends_at=charge.period_end,
        settled_until=settled,
        bounced_at=bounced_at,
        money_went_back=went_back,
        obligation_id=charge.id,
        billing_account_id=charge.billing_account_id,
        contract_line_ref=charge.contract_line_ref,
        contract_version=charge.contract_version,
        price_version_id=charge.price_version_id,
        pre_tax_amount=money(charge.pre_tax_amount),
        total_amount=money(charge.total_amount),
        period_starts_at=charge.period_start,
        period_ends_at=ends,
        invoice_id=None if invoice is None else invoice.id,
        voided=voided,
        credited_in_full=credited,
        line_id=None if line is None else line.id,
        invoice_number=None if invoice is None else invoice.document_number,
        credited_by=None if last is None else last.actor_ref,
        credited_why=None if last is None else last.reason,
        credited_at=None if last is None else last.occurred_at,
    )


def _words(db: Session, scope: TenantScope, invoice: Any, gone: Money) -> str:
    document = models.BillingDocument
    bounces = select(models.BouncedMoney.credit_note_id).where(
        models.BouncedMoney.tenant_id == scope.tenant_id,
        models.BouncedMoney.document_id == invoice.id,
        models.BouncedMoney.credit_note_id.is_not(None),
    )
    notes = db.execute(
        select(document.document_number, document.grand_total).where(
            document.tenant_id == scope.tenant_id,
            document.credits_document_id == invoice.id,
            document.document_kind == "credit_note",
            document.issued_at.is_not(None),
            document.id.not_in(bounces),
        )
    ).all()
    others = ", ".join(f"{number} ({total})" for number, total in notes)
    return (
        f"Invoice {invoice.document_number}: {gone.amount} went back; "
        f"also credited by {others}"
    )


def _gone(
    db: Session, scope: TenantScope, invoice_id: UUID, line: Any
) -> tuple[Decimal, Decimal]:
    """(what of ``line`` was taken off because the money never came in, all that
    went back where that part can't be known).

    One line: all that went back. Several: period lines share it by value, as
    the paid time does; of the rest, the money that stayed pays the lines in
    their order, so what left comes off the last line first. A credit note that
    is not a bounce's leaves no certain part.
    """
    bounced = models.BouncedMoney
    rows = db.execute(
        select(bounced.amount, bounced.credit_note_id).where(
            bounced.tenant_id == scope.tenant_id, bounced.document_id == invoice_id
        )
    ).all()
    gone = sum((Decimal(row.amount) for row in rows), Decimal(0))
    if not gone:
        return Decimal(0), Decimal(0)
    on_invoice = models.DocumentLine
    lines = db.execute(
        select(on_invoice, models.RatedObligation)
        .outerjoin(
            models.RatedObligation,
            and_(
                models.RatedObligation.tenant_id == on_invoice.tenant_id,
                models.RatedObligation.id == on_invoice.obligation_id,
            ),
        )
        .where(
            on_invoice.tenant_id == scope.tenant_id,
            on_invoice.document_id == invoice_id,
        )
        .order_by(on_invoice.line_number.desc())
    ).all()
    if len(lines) == 1:
        return min(gone, Decimal(lines[0][0].total_amount)), Decimal(0)
    document = models.BillingDocument
    void = select(models.DocumentEvent.document_id).where(
        models.DocumentEvent.tenant_id == scope.tenant_id,
        models.DocumentEvent.event_kind == "voided",
    )
    of_bounces = {row.credit_note_id for row in rows}
    notes = db.scalars(
        select(document.id).where(
            document.tenant_id == scope.tenant_id,
            document.credits_document_id == invoice_id,
            document.document_kind == "credit_note",
            document.issued_at.is_not(None),
            document.id.not_in(void),
        )
    ).all()
    if any(note not in of_bounces for note in notes):
        return Decimal(0), gone
    total = sum((Decimal(row.total_amount) for row, _ in lines), Decimal(0))
    # its owner says whether a line is ever used: a one-time price has a period too
    once = [
        row
        for row, charge in lines
        if charge is None
        or charge.period_start is None
        or _in_use_from(db, scope.tenant_id, charge) == NEVER_IN_USE
    ]
    if not total or all(row.id != line.id for row in once):
        return Decimal(0), Decimal(0)  # a period: the paid time says it
    value = sum((Decimal(row.total_amount) for row in once), Decimal(0))
    # down, so that with the periods' share it is never more than went back
    left = (min(gone, total) * value / total).quantize(
        Decimal(1).scaleb(-once[0].minor_units), ROUND_DOWN
    )
    for row in once:
        part = min(left, Decimal(row.total_amount))
        if row.id == line.id:
            return part, Decimal(0)
        left -= part
    return Decimal(0), Decimal(0)


def _last_credit(db: Session, scope: Scope, invoice_id: UUID) -> Any:
    """The issue of the newest standing credit note against an invoice."""
    plane = _models(scope)
    void = select(plane.event.document_id).where(plane.event.event_kind == "voided")
    statement = (
        select(plane.event)
        .join(plane.document, plane.document.id == plane.event.document_id)
        .where(
            plane.document.credits_document_id == invoice_id,
            plane.document.document_kind == "credit_note",
            plane.document.id.not_in(void),
            plane.event.event_kind == "issued",
        )
        .order_by(plane.event.occurred_at.desc())
        .limit(1)
    )
    found = db.execute(_where_scope(statement, scope, plane.document))
    return found.scalars().first()


def get_charge_tax_terms(
    db: Session, *, scope: Scope, obligation_id: UUID
) -> tuple[str, bool] | None:
    """(what the tax side was told, whether the price included tax) of an
    accepted charge, as its invoice keeps it; None where it carries no tax."""
    plane = _models(scope)
    charge = _one(db, scope=scope, model=plane.obligation, row_id=obligation_id)
    if charge.tax_evidence is None:
        return None
    money = _money(charge.tax_amount, charge.currency, charge.minor_units)
    for item in _decode_tax_evidence(
        charge.tax_evidence, scope=scope, tax_amount=money
    ):
        if item.purpose == "invoice_tax":
            said = item.determination
            return said.evidence_ref, any(c.inclusive for c in said.components)
    return None


@dataclass(frozen=True, slots=True)
class PaidTimeChangeV1:
    """A shortened paid period and the charge it was paid by."""

    change_id: UUID
    billing_account_id: UUID
    invoice_id: UUID
    period_starts_at: datetime
    paid_until: datetime
    used_unpaid: Money
    recorded_at: datetime
    source_system: str
    source_kind: str
    source_fact_id: str
    source_fact_version: str
    contract_line_ref: str
    contract_version: str
    price_version_id: str


def get_paid_time_changes(
    db: Session,
    tenant_id: UUID,
    *,
    change_id: UUID | None = None,
    billing_account_id: UUID | None = None,
    unpaid_only: bool = False,
) -> tuple[PaidTimeChangeV1, ...]:
    """Shortened periods, oldest first. ``unpaid_only``: those with used time
    nothing pays."""
    change, line, charge = (
        models.PaidTimeChange,
        models.DocumentLine,
        models.RatedObligation,
    )
    statement = (
        select(change, charge)
        .join(line, line.document_id == change.document_id)
        .join(charge, charge.id == line.obligation_id)
        .where(
            change.tenant_id == tenant_id,
            line.tenant_id == tenant_id,
            charge.tenant_id == tenant_id,
            charge.period_start == change.period_start,
            charge.period_end == change.period_end,
        )
        .order_by(change.recorded_at, change.id)
    )
    if change_id is not None:
        statement = statement.where(change.id == change_id)
    if billing_account_id is not None:
        statement = statement.where(change.billing_account_id == billing_account_id)
    if unpaid_only:
        statement = statement.where(change.used_unpaid > 0)
    found: dict[UUID, PaidTimeChangeV1] = {}
    for row, paid in db.execute(statement):
        found.setdefault(
            row.id,
            PaidTimeChangeV1(
                change_id=row.id,
                billing_account_id=row.billing_account_id,
                invoice_id=row.document_id,
                period_starts_at=row.period_start,
                paid_until=row.paid_until,
                used_unpaid=_money(row.used_unpaid, row.currency, row.minor_units),
                recorded_at=row.recorded_at,
                source_system=paid.source_system,
                source_kind=paid.source_kind,
                source_fact_id=paid.source_fact_id,
                source_fact_version=paid.source_fact_version,
                contract_line_ref=paid.contract_line_ref,
                contract_version=paid.contract_version,
                price_version_id=paid.price_version_id,
            ),
        )
    return tuple(found.values())


__all__ = [
    "BilledChargeV1",
    "PaidTimeChangeV1",
    "get_billed_charge",
    "get_paid_time_changes",
]
