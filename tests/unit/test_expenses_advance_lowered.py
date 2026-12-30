"""An approver may allow less of an advance, with a reason, and never more."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_expenses.advance_approval import _lower
from dotmac_expenses.contracts import InvalidCommand


def _advance(approved: Decimal | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        amount=Decimal("100"),
        approved_amount=approved,
        lowered_reason=None,
        currency_code="NGN",
    )


@pytest.mark.parametrize("amount", ["101", "0", "-1", "10.001", "NaN"])
def test_an_amount_out_of_bounds_is_refused(amount: str) -> None:
    row = _advance()
    with pytest.raises(InvalidCommand):
        _lower(row, Decimal(amount), "why")  # type: ignore[arg-type]
    assert row.approved_amount is None


def test_it_goes_down_only_and_says_why() -> None:
    row = _advance()
    with pytest.raises(InvalidCommand):
        _lower(row, Decimal("60"), " ")  # type: ignore[arg-type]
    _lower(row, Decimal("60"), "Enough")  # type: ignore[arg-type]
    with pytest.raises(InvalidCommand):
        _lower(row, Decimal("61"), "More")  # type: ignore[arg-type]
    assert (row.approved_amount, row.lowered_reason) == (Decimal("60"), "Enough")
