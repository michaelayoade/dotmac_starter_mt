"""One bank reference in one bank account, typed and imported: one transfer."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import paid_twice, payment_banks, payment_import
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in


def _command(source: str, *, reason: str = "", bank: str = "GTB") -> SimpleNamespace:
    return SimpleNamespace(
        source_system=source,
        source_settlement_key="bank 1",
        another_payment=reason,
        cash_destination_ref=bank,
        billing_account_id=uuid4(),
        amount=Money.of("45000", Currency("NGN", 2)),
    )


def _first(monkeypatch, *, bank: str = "GTB", gone: bool = False) -> object:
    """An earlier payment with the reference, of another customer."""
    row = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        paid_twice, "lock_stripe", stand_in(paid_twice.lock_stripe, lambda *a: None)
    )
    monkeypatch.setattr(
        payment_banks,
        "lock_bank",
        stand_in(payment_banks.lock_bank, lambda *a: None),
    )
    monkeypatch.setattr(
        payment_banks, "bank_of", stand_in(payment_banks.bank_of, lambda *a: bank)
    )
    monkeypatch.setattr(
        paid_twice,
        "_never_came_in",
        stand_in(paid_twice._never_came_in, lambda *a: gone),
    )
    return SimpleNamespace(
        row=row, db=SimpleNamespace(scalar=lambda q: None, scalars=lambda q: [row])
    )


@pytest.mark.parametrize("source", ["by_hand", "import"])
def test_the_second_stops_and_names_the_first(monkeypatch, source) -> None:
    first = _first(monkeypatch)
    with pytest.raises(BillingRuleViolation) as refused:
        paid_twice.refuse_reference_in(
            first.db, tenant_id=uuid4(), command=_command(source)
        )
    assert refused.value.code == "billing.reference_in"
    assert refused.value.details["other"] == str(first.row.id)


@pytest.mark.parametrize("bank", ["", "GTB"])
def test_a_payment_that_names_no_bank_may_be_in_any(monkeypatch, bank) -> None:
    first = _first(monkeypatch, bank="" if bank else "GTB")
    with pytest.raises(BillingRuleViolation):
        paid_twice.refuse_reference_in(
            first.db, tenant_id=uuid4(), command=_command("import", bank=bank)
        )


@pytest.mark.parametrize(
    ("there", "command"),
    [
        ({"bank": "ZEN"}, _command("import")),  # another bank account
        ({"gone": True}, _command("import")),  # the first never came in
        ({}, _command("import", reason="a second transfer")),
        ({}, _command("bank_line")),  # bank matching is not asked
        ({}, _command("payments:paystack")),
        ({}, _command("sales")),
    ],
)
def test_what_passes(monkeypatch, there, command) -> None:
    first = _first(monkeypatch, **there)
    paid_twice.refuse_reference_in(first.db, tenant_id=uuid4(), command=command)


def test_spaces_and_capitals_take_the_same_turn() -> None:
    assert paid_twice.reference_stripe("BANK-1") == paid_twice.reference_stripe(
        " bank - 1 "
    )


def test_a_file_holds_its_references_after_its_banks(monkeypatch) -> None:
    monkeypatch.setattr(
        payment_import,
        "_accounts",
        stand_in(payment_import._accounts, lambda *a: [SimpleNamespace(id="a")]),
    )
    rows = [SimpleNamespace(first={"paid_into": "GTB", "reference": "BANK-1"})]
    stripe = paid_twice.reference_stripe("bank-1")
    assert sorted(PAYMENT_KIND.locks(None, rows)) == [
        "1:a",
        "2:GTB",
        f"3:{stripe:02d}",
    ]
