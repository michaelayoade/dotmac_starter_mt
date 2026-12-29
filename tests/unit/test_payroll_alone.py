"""Payroll loads and pays without banking."""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_payroll import pay, payment_actions, payment_list
from dotmac_payroll.bank import module as with_bank
from dotmac_payroll.manifest import module

SRC = Path(payment_list.__file__).parent


def test_only_the_file_composed_with_banking_imports_it():
    found = {
        path.name
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("dotmac_banking")
    }
    assert found == {"bank.py"}
    assert set(with_bank.dependencies) == {"payroll", "banking", "integration"}


def test_paid_outside_names_no_account():
    assert payment_actions.paid_from(payment_actions.OUTSIDE) is None


def test_the_listed_number_is_partly_hidden():
    names = {column.name for column in payment_list.PAYMENT_LIST.columns}
    assert "account_number" not in names and "account_covered" in names
    assert payment_list._covered("0123456789") == "****6789"
    assert payment_list._covered("12345") == "****"
    assert payment_list.PAYMENT_LIST in module.datasets


class _Claims:
    def __init__(self, held: str | None) -> None:
        self.held, self.written = held, []

    def standing(self, *args: object) -> str | None:
        return self.held

    def claim(self, *args: object) -> None:
        self.written.append(args)


@pytest.mark.parametrize("off", ["banking", "payroll_bank"])
def test_a_claim_that_stands_stops_paying_by_hand_while_the_bank_part_is_off(
    monkeypatch, off
):
    monkeypatch.setattr(pay, "is_absent", lambda code: code == off)
    monkeypatch.setattr(pay, "_guard", lambda: _Claims("in a file"))
    ctx = SimpleNamespace(db=None, tenant_id=None)
    with pytest.raises(pay.Refused, match="Switch Banking on"):
        pay.claim_loan_by_hand(ctx, None, "ref")
    monkeypatch.setattr(pay, "_guard", lambda: None)  # claims can't be read
    with pytest.raises(pay.Refused, match="Switch Banking on"):
        pay.claim_loan_by_hand(ctx, None, "ref")


@pytest.mark.parametrize("off", ["banking", "payroll_bank"])
def test_with_no_claim_paying_by_hand_works_and_writes_none(monkeypatch, off):
    claims = _Claims(None)
    monkeypatch.setattr(pay, "is_absent", lambda code: code == off)
    monkeypatch.setattr(pay, "_guard", lambda: claims)
    pay.claim_loan_by_hand(SimpleNamespace(db=None, tenant_id=None), None, "ref")
    assert claims.written == []
