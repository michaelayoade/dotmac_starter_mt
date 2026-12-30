"""Supplier bills and payments where neither Banking nor Tax runs: everything
is paid by hand and nobody is asked about a bank; what needs Tax is refused in
words. The composition is the real one, of three modules."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_approvals.manifest import module as approvals
from dotmac_banking.manifest import module as banking
from dotmac_kernel import contributions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.modules import ModuleManifest
from dotmac_party.manifest import module as party
from dotmac_payables import refunds, tax_on_bills, tax_release, withholding
from dotmac_payables.bank_link import module as with_banking
from dotmac_payables.bank_questions import BY_BANK, HAND, _sheet_ways, said_how
from dotmac_payables.contracts import (
    InvalidTransition,
    SupplierPaymentStatus,
    SupplierPaymentWithholdingInput,
)
from dotmac_payables.manifest import module as payables
from dotmac_payables.service import (
    _cancel_supplier_payment,
    reverse_supplier_payment,
    supplier_liability_balance,
)
from dotmac_payables.tax_link import module as with_tax
from dotmac_payables.with_bank import bank, bank_runs
from dotmac_payables.with_tax import TaxMissing, supplier_tax, tax_runs
from dotmac_tax.manifest import module as tax
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import (
    NOW,
    SUPPLIER,
    TENANT,
    WHT,
    _approve,
    _command,
    _create,
    _obligation,
    _record,
    db,
)

__all__ = ["db"]  # the fixture, used by name

ALONE = (payables, approvals, party)


@pytest.fixture
def compose() -> Iterator[object]:
    """Runs these modules and no other; what ran before is put back."""
    before = {
        k: v
        for k, v in vars(contributions).items()
        if k.startswith("_") and k != "__builtins__"
    }

    def run(*modules: ModuleManifest) -> None:
        install_contributions(ContributionRegistry(modules))

    yield run
    for name, value in before.items():
        setattr(contributions, name, value)


@pytest.fixture
def alone(
    db: Session,
    compose,
    monkeypatch: pytest.MonkeyPatch,
) -> Session:
    compose(*ALONE)
    # the shared fixture stands in for Tax; here Tax must be missed
    monkeypatch.setattr(withholding, "supplier_tax", supplier_tax)
    return db


def _owed(db: Session) -> Decimal:
    return supplier_liability_balance(
        db, tenant_id=TENANT, supplier_ref=SUPPLIER, currency_code="NGN"
    )


def _reverse(db: Session, payment) -> None:
    reverse_supplier_payment(
        db,
        scope=TenantScope(TENANT),
        payment_id=payment.id,
        reason="sent back",
        reversal_date=date(2026, 9, 5),
        reversed_by="user:reverser",
        idempotency_key="pay:reverse",
        idempotency_expires_at=None,
        reversed_at=NOW,
    )


def test_payables_requires_neither() -> None:
    assert not {"banking", "tax"} & set(payables.dependencies)
    assert {"banking", "tax"} <= set(payables.works_with)


def test_without_banking_nothing_is_asked_and_nothing_noted(compose) -> None:
    compose(*ALONE)
    source = uuid.uuid4()
    assert not bank_runs()
    answers = bank()
    assert answers.standing(None, TENANT, "payables.supplier_payment", source) is None
    assert not answers.accounts_to_choose(None, TENANT, None)
    assert not answers.left_choices(None, TENANT, "payables.supplier_payment", source)


def test_how_it_is_paid_is_asked_only_where_there_is_a_choice(compose) -> None:
    compose(*ALONE)
    assert _sheet_ways(None, uuid.uuid4()) == []
    assert said_how(None) == HAND
    compose(*ALONE, banking, with_banking)
    assert [x.value for x in _sheet_ways(None, uuid.uuid4())] == [HAND, BY_BANK]
    assert said_how({"how_paid": "bank"}) == BY_BANK
    for unsaid in (None, {}, {"how_paid": ""}, {"how_paid": "cheque"}):
        with pytest.raises(BadRequestError, match="Say how it is paid"):
            said_how(unsaid)


def test_a_payment_is_made_and_taken_back(alone: Session) -> None:
    due = _obligation(alone, amount="53750")
    payment = _create(alone, _command([(due, "30000")]))
    _approve(alone, payment)
    _record(alone, payment)
    assert _owed(alone) == Decimal("23750")
    _reverse(alone, payment)
    assert payment.status == SupplierPaymentStatus.REVERSED
    assert _owed(alone) == Decimal("53750")


@pytest.mark.parametrize("move", ["cancel", "pay", "reverse"])
def test_a_payment_with_tax_withheld_does_not_move_without_tax(
    db: Session,
    compose,
    monkeypatch: pytest.MonkeyPatch,
    move: str,
) -> None:
    """Tax was switched off afterwards: its register would not hear of it."""
    due = _obligation(db, amount="1000")
    kept = SupplierPaymentWithholdingInput(WHT, Decimal("50"), "Tax withheld", "C-1")
    payment = _create(db, _command([(due, "1000")], wht=(kept,)))
    _approve(db, payment)
    if move == "reverse":
        _record(db, payment)
    before = (payment.status, _owed(db))
    compose(*ALONE)
    monkeypatch.setattr(withholding, "supplier_tax", supplier_tax)

    def press() -> None:
        if move == "cancel":
            _cancel_supplier_payment(
                db,
                scope=TenantScope(TENANT),
                payment_id=payment.id,
                reason="not needed",
                cancelled_by="user:ap",
                idempotency_key="pay:cancel",
                idempotency_expires_at=None,
                cancelled_at=NOW,
            )
        elif move == "pay":
            _record(db, payment)
        else:
            _reverse(db, payment)

    with pytest.raises(TaxMissing, match="Switch Tax on first"):
        press()
    db.refresh(payment)
    assert (payment.status, _owed(db)) == before


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(db=None, tenant_id=TENANT, now=NOW)


def test_vat_to_claim_needs_tax_and_vat_that_is_cost_does_not(compose) -> None:
    compose(*ALONE)
    line = SimpleNamespace(
        line=1,
        tax=Decimal("3750.00"),
        tax_code=uuid.uuid4(),
        tax_not_deductible=False,
        tax_account="tax",
        expense_account="cost",
        order_line=None,
        asset_category_id=None,
    )
    with pytest.raises(TaxMissing, match="This needs Tax"):
        tax_on_bills.said_on_line(_ctx(), line, date(2026, 1, 5), "NGN")
    line.tax_code, line.tax_not_deductible = None, True
    kept = tax_on_bills.said_on_line(_ctx(), line, date(2026, 1, 5), "NGN")
    assert (kept["tax_account_ref"], kept["deductible_tax"]) == ("cost", 0)


def test_held_vat_holds_no_period_without_tax(
    compose, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tax_release.service, "_deferral_policies", lambda db, tenant: {"later": None}
    )
    compose(*ALONE)
    tax_release.hold(_ctx())  # asks nobody
    compose(*ALONE, tax, with_tax)
    assert tax_runs()


def test_money_a_supplier_pays_back_needs_banking(compose) -> None:
    compose(*ALONE)
    with pytest.raises(InvalidTransition, match="switch Banking on first"):
        refunds._received_into(_ctx(), SimpleNamespace(received_into=None))
