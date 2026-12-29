"""A loan approval withdrawn and a pay-out taken back (not run)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import pay


def _loan(**said):
    values = {
        "id": uuid4(),
        "tenant_id": uuid4(),
        "status": "paid_out",
        "principal": Decimal(100),
        "written_off": Decimal(0),
        "over_payslip_id": None,
        "corrected_payslip_id": None,
        "approved_by": uuid4(),
    }
    return SimpleNamespace(**{**values, **said})


@pytest.fixture
def booked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    taken: list[str] = []
    monkeypatch.setattr(pay, "owed", lambda db, loan: loan.principal)
    monkeypatch.setattr(pay, "_on_a_live_run", lambda db, loan: False)
    monkeypatch.setattr(pay, "_guard", lambda: None)
    monkeypatch.setattr(pay, "_record", stand_in(pay._record, lambda *args: None))
    monkeypatch.setattr(
        pay.books,
        "take_back",
        lambda db, loan, kind, document, actor: taken.append(kind),
    )
    return taken


def _db():
    return SimpleNamespace(flush=lambda: None)


def _with(monkeypatch: pytest.MonkeyPatch, loan) -> dict:
    monkeypatch.setattr(pay, "_loan", stand_in(pay._loan, lambda *args: loan))
    return {"tenant_id": loan.tenant_id, "actor": uuid4(), "loan_id": loan.id}


def test_an_unpaid_approval_goes_back_to_new(monkeypatch, booked) -> None:
    loan = _loan(status="approved")
    pay.withdraw_loan_approval(_db(), **_with(monkeypatch, loan))
    assert loan.status == "draft" and loan.approved_by is None and booked == []


def test_an_approved_claim_ends_and_its_entry_is_reversed(monkeypatch, booked) -> None:
    loan = _loan(over_payslip_id=uuid4())
    pay.withdraw_loan_approval(_db(), **_with(monkeypatch, loan))
    assert loan.status == "dropped" and booked == ["loan_claim"]


def test_a_pay_out_is_taken_back_only_while_all_is_owed(monkeypatch, booked) -> None:
    loan = _loan()
    who = _with(monkeypatch, loan)
    monkeypatch.setattr(pay, "owed", lambda db, loan: Decimal(40))
    with pytest.raises(pay.Refused):
        pay.take_back_pay_out(_db(), **who, reason="wrong person")
    monkeypatch.setattr(pay, "owed", lambda db, loan: loan.principal)
    pay.take_back_pay_out(_db(), **who, reason="wrong person")
    assert loan.status == "dropped" and booked == ["loan_payout"]


def test_a_write_off_taken_back_is_owed_again(monkeypatch, booked) -> None:
    loan = _loan(written_off=Decimal(100), write_offs_undone=0, employee_ref="x")
    monkeypatch.setattr(
        pay.books,
        "write_off_back",
        lambda db, loan, day, actor: booked.append("back"),
    )
    pay.take_back_write_off(_db(), **_with(monkeypatch, loan), reason="wrong loan")
    assert loan.written_off == 0 and loan.write_offs_undone == 1
    assert booked == ["back"]
