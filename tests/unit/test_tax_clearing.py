"""What filing a return books."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_tax import books, clearing
from dotmac_tax.clearing import reverse_at_rejection

_NONE = (Decimal(0), Decimal(0))


def _sides(before: tuple, added: tuple) -> dict[str, tuple[Decimal, Decimal]]:
    found = clearing.entry_lines(before, added, "vat")
    return {x.role: (x.debit, x.credit) for x in found}


def test_output_less_input_is_owed() -> None:
    found = _sides(_NONE, (Decimal(100), Decimal(30)))
    assert found[books.TAX_OUTPUT] == (100, 0)
    assert found[books.TAX_INPUT] == (0, 30)
    assert found[books.TAX_OWED] == (0, 70)
    assert books.TAX_TO_RECEIVE not in found


def test_a_return_in_our_favour_is_money_to_receive() -> None:
    found = _sides(_NONE, (Decimal(10), Decimal(30)))
    assert found[books.TAX_TO_RECEIVE] == (20, 0)
    assert books.TAX_OWED not in found


def test_a_new_version_books_the_difference_across_nought() -> None:
    found = _sides((Decimal(100), Decimal(0)), (Decimal(0), Decimal(150)))
    assert found[books.TAX_OWED] == (100, 0)
    assert found[books.TAX_TO_RECEIVE] == (50, 0)
    assert found[books.TAX_INPUT] == (0, 150)


def test_a_rejected_return_takes_its_clearing_entry_back(monkeypatch) -> None:
    seen: list[dict] = []

    class Ledger:
        def reverse(self, db, **how):
            seen.append(how)

    monkeypatch.setattr("dotmac_tax.clearing.bound_ledger", lambda: Ledger())
    row = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    reverse_at_rejection(None, row, actor="someone", day=date(2026, 8, 20))
    assert [(x["kind"], x["document_id"]) for x in seen] == [
        ("return_clearing", row.id)
    ]


def test_withheld_and_other_tax_move_to_owed() -> None:
    found = _sides(_NONE, (Decimal(0), Decimal(0), Decimal(40), Decimal(5)))
    assert found[books.TAX_WITHHELD] == (40, 0)
    assert found[books.TAX_ACCRUED] == (5, 0)
    assert found[books.TAX_OWED] == (0, 45)


@pytest.mark.parametrize(
    ("adjustment", "to_receive"), [(10, 0), (-30, 0), (-30, 20), (-30, 50)]
)
def test_an_adjustment_keeps_the_entry_balanced(adjustment, to_receive) -> None:
    lines = clearing.entry_lines(
        _NONE,
        (Decimal(100), Decimal(0)),
        "vat",
        Decimal(adjustment),
        Decimal(to_receive),
    )
    assert sum(x.debit for x in lines) == sum(x.credit for x in lines)
    used = sum(x.credit for x in lines if x.role == books.TAX_TO_RECEIVE)
    assert used == min(max(-adjustment, 0), to_receive)
    owed = sum(x.credit - x.debit for x in lines if x.role == books.TAX_OWED)
    assert owed == 100 + adjustment


@pytest.mark.parametrize(("left", "refused"), [("0", True), ("50", False)])
def test_money_to_receive_used_later_holds_its_return(
    monkeypatch, left, refused
) -> None:
    later = SimpleNamespace(adjustment_amount=Decimal("-50"), tenant_id=uuid4())
    period = SimpleNamespace(
        period_start=date(2026, 8, 1), period_end=date(2026, 8, 31)
    )
    db = SimpleNamespace(
        get=lambda *a: SimpleNamespace(definition_id=uuid4(), period_end=date.min),
        execute=lambda *a: SimpleNamespace(all=lambda: [(later, period)]),
    )
    monkeypatch.setattr(
        clearing,
        "standing_to_receive",
        lambda db, row, without=None: Decimal(left if without else "50"),
    )
    row = SimpleNamespace(id=uuid4(), obligation_id=uuid4(), tenant_id=uuid4())
    if refused:
        with pytest.raises(ConflictError, match="reject that one first"):
            clearing.refuse_if_used_later(db, row)
    else:
        clearing.refuse_if_used_later(db, row)
