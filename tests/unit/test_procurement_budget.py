"""What is asked of the budget: once for what is promised. Not run."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_procurement import budget
from dotmac_procurement.budget import _account, _add


def test_only_a_line_that_names_an_account_is_asked() -> None:
    held: dict = {}
    account = uuid4()
    _add(held, str(account), Decimal(5))
    _add(held, str(account), Decimal(3))
    _add(held, "stationery", Decimal(9))
    _add(held, None, Decimal(9))
    _add(held, str(uuid4()), Decimal(0))
    assert held == {account: Decimal(8)} and _account("x") is None


@pytest.mark.parametrize(
    ("unit", "refs", "said", "judged"),
    [
        ("NGN", [str(uuid4())], "", True),
        (
            "NGN",
            [str(uuid4()), None],
            "Not judged: 1 of 2 lines name no account.",
            True,
        ),
        ("NGN", ["x"], "Not judged: 1 of 1 lines name no account.", False),
        ("USD", [str(uuid4())], "Not judged: another currency.", False),
    ],
)
def test_what_is_not_asked_is_said(monkeypatch, unit, refs, said, judged) -> None:
    monkeypatch.setattr(budget, "company_currency", lambda db, tenant_id: "NGN")
    assert budget._not_judged(None, uuid4(), unit, refs) == (said, judged)
