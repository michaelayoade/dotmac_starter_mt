"""A part paid with less than chosen is said (P9); the receipt of a part is the
payer's, so none is made for it (P8). Stand-ins for the records. Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import paper_buttons, papers, passing, pay_for_others
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in

TENANT, LINE, PAYER, THEIRS = (uuid.uuid4() for _ in range(4))


@pytest.mark.parametrize(("paid", "told"), [("75.00", True), ("100.00", False)])
def test_paid_with_less_than_chosen_is_said_and_told(monkeypatch, paid, told):
    line = SimpleNamespace(
        id=LINE,
        invoice_id=uuid.uuid4(),
        amount=Decimal("100.00"),
        amount_paid=None,
        state=pay_for_others.PartState.WAITING,
        why=None,
    )
    payer = SimpleNamespace(id=PAYER, customer_id=uuid.uuid4(), minor_units=2)
    theirs = SimpleNamespace(id=THEIRS, customer_id=uuid.uuid4())
    invoice = SimpleNamespace(id=line.invoice_id, issued_at=datetime.now(UTC))
    open_amounts = iter([Decimal("100.00"), Decimal("100.00") - Decimal(paid)])
    said: list = []
    for name, answer in {
        "_ends": lambda *a: (payer, theirs),
        "_agreed_locked": lambda *a: True,
        "_waiting": lambda *a: line,
        "open_to_pay": lambda *a: (next(open_amounts), Decimal("100.00")),
        "_release": lambda *a: None,
        "_job_run": lambda *a: None,
        "customer_name": lambda *a: "Made Up",
        "_tell": lambda ctx, row, declaration, amounts: said.append(
            (declaration.code, amounts)
        ),
    }.items():
        monkeypatch.setattr(pay_for_others, name, answer)
    monkeypatch.setattr(
        passing, "lock_accounts", stand_in(passing.lock_accounts, lambda *a: None)
    )
    monkeypatch.setattr(
        pay_for_others.money_buttons,
        "_row",
        stand_in(pay_for_others.money_buttons._row, lambda *a: invoice),
    )
    monkeypatch.setattr(
        pay_for_others.money_buttons, "_money", lambda amount, a: amount
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None),
        tenant_id=TENANT,
        now=datetime.now(UTC),
    )
    pay_for_others.pay_line(ctx, LINE)
    assert (line.state, line.amount_paid) == (
        pay_for_others.PartState.PAID,
        Decimal(paid),
    )
    assert bool(line.why) is told
    expected = (
        "billing.payment_for_others_short",
        {"amount": Decimal("100.00"), "paid": Decimal(paid)},
    )
    assert said == ([expected] if told else [])


def test_no_receipt_is_made_of_a_part(monkeypatch):
    part = SimpleNamespace(passed_from_settlement_id=uuid.uuid4(), billing_account_id=1)
    monkeypatch.setattr(papers, "_row", stand_in(papers._row, lambda *a: part))
    with pytest.raises(ActionRefused) as refused:
        papers._receipt_paper(SimpleNamespace(), uuid.uuid4())
    assert refused.value.word == paper_buttons.PART_OF_ANOTHERS
