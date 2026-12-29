"""A credit goes to what is still owed, the earliest first. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from dotmac_payables.bills import _share


def test_never_more_than_is_owed() -> None:
    due = [SimpleNamespace(outstanding_amount=Decimal(x)) for x in (0, 30, 50)]
    shares = _share(due, Decimal(100))  # type: ignore[arg-type]
    assert [amount for _, amount in shares] == [Decimal(30), Decimal(50)]
    assert [a for _, a in _share(due, Decimal(40))] == [Decimal(30), Decimal(10)]  # type: ignore[arg-type]
