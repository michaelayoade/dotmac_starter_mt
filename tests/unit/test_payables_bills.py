"""Bills against orders, one supplier number, money committed to a payment
(D-69) and advances taken off bills (D-155)."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Locked
from dotmac_payables import actions, match, models
from dotmac_payables.contracts import (
    ApplyCredit,
    Conflict,
    CreateCreditNote,
    CreateSupplierInvoice,
    InvalidAmount,
    ObligationSchedule,
    ObligationStatus,
    PayableLineInput,
)
from dotmac_payables.records import SupplierAdvance, SupplierAdvanceUse
from dotmac_payables.service import (
    apply_credit_note,
    approve_credit_note,
    approve_invoice,
    create_credit_note,
    create_invoice,
    submit_credit_note,
    submit_invoice,
)
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import (
    LIABILITY,
    NOW,
    SUPPLIER,
    TENANT,
    _command,
    _obligation,
    db,  # noqa: F401  (fixture)
)
from tests.unit.test_payables_supplier_payments import (
    _create as _prepare,
)

SCOPE = TenantScope(TENANT)


def _line(quantity: str, price: str, **said: object) -> PayableLineInput:
    return PayableLineInput(
        description="Fibre cable",
        quantity=Decimal(quantity),
        unit_price=Decimal(price),
        posting_account_ref="account:5100",
        **said,  # type: ignore[arg-type]
    )


def _bill(number: str, line: PayableLineInput) -> CreateSupplierInvoice:
    return CreateSupplierInvoice(
        number=f"B-{uuid.uuid4().hex[:8]}",
        supplier_ref=SUPPLIER,
        supplier_name_snapshot="Fibre Vendor Ltd",
        supplier_document_number=number,
        invoice_date=date(2026, 8, 1),
        received_date=date(2026, 8, 2),
        currency_code="NGN",
        exchange_rate=Decimal(1),
        liability_account_ref=LIABILITY,
        lines=(line,),
        schedule=(ObligationSchedule(date(2026, 8, 31), line.total_amount),),
    )


def _create(session: Session, command: CreateSupplierInvoice) -> models.SupplierInvoice:
    return create_invoice(
        session,
        scope=SCOPE,
        command=command,
        idempotency_key=command.number,
        idempotency_expires_at=None,
        recorded_at=NOW,
    )


def test_one_supplier_number_however_it_is_typed(db: Session) -> None:  # noqa: F811
    _create(db, _bill("FV 001", _line("1", "10")))
    with pytest.raises(Conflict):
        _create(db, _bill("fv-001", _line("1", "10")))


@pytest.mark.parametrize(
    "quantity,price,refused",
    [("5", "100", False), ("6", "100", True), ("5", "101", True)],
)
def test_bill_against_order_and_receipt(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    quantity: str,
    price: str,
    refused: bool,
) -> None:
    order, order_line = uuid.uuid4(), uuid.uuid4()
    facts = match.OrderLineFacts(
        order_id=order,
        supplier_refs=(SUPPLIER,),
        currency_code="NGN",
        ordered=Decimal(10),
        received=Decimal(5),
        unit_price=Decimal(100),
        status="approved",
    )
    monkeypatch.setattr(match, "_orders", lambda db, tenant, ids: {order_line: facts})
    monkeypatch.setattr(
        match,
        "resolve",
        lambda db, spec, **said: "refuse" if spec is match.BILL_CEILING else 0,
    )
    invoice = _create(
        db,
        _bill(
            "M-1",
            _line(quantity, price, order_id=order, order_line_id=order_line),
        ),
    )
    submit_invoice(
        db,
        scope=SCOPE,
        invoice_id=invoice.id,
        submitted_by="user:ap",
        submitted_at=NOW,
    )

    def approve() -> None:
        approve_invoice(
            db,
            scope=SCOPE,
            invoice_id=invoice.id,
            approval_reference="ok",
            approved_by="user:ap",
            idempotency_key="m",
            idempotency_expires_at=None,
            approved_at=NOW,
        )

    if refused:
        with pytest.raises(InvalidAmount):
            approve()
    else:
        approve()


def test_d69_a_waiting_payment_holds_its_amount(db: Session) -> None:  # noqa: F811
    due = _obligation(db, amount="1000")
    _prepare(db, _command([(due, "1000")]))
    credit = create_credit_note(
        db,
        scope=SCOPE,
        command=CreateCreditNote(
            number="CN-1",
            supplier_ref=SUPPLIER,
            supplier_name_snapshot="Fibre Vendor Ltd",
            supplier_document_number="CN-1",
            credit_date=date(2026, 8, 3),
            currency_code="NGN",
            exchange_rate=Decimal(1),
            liability_account_ref=LIABILITY,
            lines=(_line("1", "100"),),
        ),
        idempotency_key="cn",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    submit_credit_note(
        db,
        scope=SCOPE,
        credit_note_id=credit.id,
        submitted_by="user:ap",
        submitted_at=NOW,
    )
    approve_credit_note(
        db,
        scope=SCOPE,
        credit_note_id=credit.id,
        approval_reference="ok",
        approved_by="user:ap",
        idempotency_key="cn:approve",
        idempotency_expires_at=None,
        approved_at=NOW,
    )
    with pytest.raises(InvalidAmount, match="waiting"):
        apply_credit_note(
            db,
            scope=SCOPE,
            command=ApplyCredit(credit.id, due.id, Decimal(100), "user:ap"),
            idempotency_key="apply",
            idempotency_expires_at=None,
            applied_at=NOW,
        )


def test_d155_an_advance_settles_the_bill(db: Session) -> None:  # noqa: F811
    supplier = uuid.uuid4()
    due = _obligation(db, amount="1000", supplier=str(supplier))
    invoice = db.get(models.SupplierInvoice, due.invoice_id)
    advance = SupplierAdvance(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=supplier,
        currency_code="NGN",
        paid=Decimal(400),
        used=None,
        status="paid",
    )
    use = SupplierAdvanceUse(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        advance=advance.id,
        obligation=str(due.id),
        currency_code="NGN",
        taken=Decimal(400),
    )
    locked = Locked(
        rows={
            SupplierAdvance: [advance],
            models.PaymentObligation: [due],
            models.SupplierInvoice: [invoice],
        },
        actor_id="user:ap",
        tenant_id=TENANT,
    )
    actions._take_off(locked, use, None, NOW)
    assert due.outstanding_amount == Decimal(600)
    assert due.status == ObligationStatus.PARTIALLY_SETTLED
    assert advance.used == Decimal(400)
    actions._put_back(locked, use, None, NOW)
    assert due.outstanding_amount == Decimal(1000)
    assert advance.used == 0


def _over_receipt(db: Session, monkeypatch: pytest.MonkeyPatch) -> object:  # noqa: F811
    order, order_line = uuid.uuid4(), uuid.uuid4()
    facts = match.OrderLineFacts(
        order_id=order,
        supplier_refs=(SUPPLIER,),
        currency_code="NGN",
        ordered=Decimal(10),
        received=Decimal(5),
        unit_price=Decimal(100),
        status="approved",
    )
    monkeypatch.setattr(match, "_orders", lambda db, tenant, ids: {order_line: facts})
    monkeypatch.setattr(
        match,
        "resolve",
        lambda db, spec, **said: "warn" if spec is match.BILL_CEILING else 0,
    )
    return _create(
        db,
        _bill("W-1", _line("6", "100", order_id=order, order_line_id=order_line)),
    )


def test_above_what_was_received_waits_even_with_an_explanation(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invoice = _over_receipt(db, monkeypatch)
    with pytest.raises(InvalidAmount, match="approval"):
        match.check_match(
            db, tenant_id=TENANT, invoice=invoice, explanation="agreed by phone"
        )
    match.check_match(
        db,
        tenant_id=TENANT,
        invoice=invoice,
        explanation="agreed by phone",
        excess_approved=True,
    )


def test_a_reversed_bill_frees_its_supplier_number(db: Session) -> None:  # noqa: F811
    first = _create(db, _bill("FV 007", _line("1", "10")))
    first.reversed_at = NOW
    db.flush()
    again = _create(db, _bill("FV 007", _line("1", "12")))
    assert again.id != first.id
