"""A press that pays from a bank account says what Banking writes with it, by
Banking's own public name. Not run."""

from __future__ import annotations

from dotmac_banking import payment_writes
from dotmac_banking.models import PaymentClaim
from dotmac_expenses import bank_pay, money


def test_the_press_says_the_claim_banking_writes(monkeypatch) -> None:
    assert PaymentClaim in payment_writes()
    monkeypatch.setattr(money, "_paid_once", bank_pay._BankRecord())
    assert money.paid_once_writes() == payment_writes()
