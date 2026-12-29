"""'Money on your account' never reads higher than the account's money lanes.

Written new, not run.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import account_pages as customer_accounts
from dotmac_kernel.testing.stand_ins import stand_in


def _amount(value: str) -> SimpleNamespace:
    return SimpleNamespace(amount=Decimal(value))


@pytest.mark.parametrize(
    ("posted", "unrestricted", "lanes", "shown", "held"),
    [
        ("5000.00", "5000.00", "5000.00", "5000.00", "0.00"),
        # a payment already used bounced, then 5,000 came in
        ("5000.00", "5000.00", "0.00", "0.00", "0.00"),
        ("10000.00", "5000.00", "5000.00", "0.00", "5000.00"),
        ("8000.00", "6000.00", "-1000.00", "0.00", "0.00"),
    ],
)
def test_never_more_than_the_lanes_hold(
    monkeypatch: pytest.MonkeyPatch,
    posted: str,
    unrestricted: str,
    lanes: str,
    shown: str,
    held: str,
) -> None:
    found = SimpleNamespace(posted=_amount(posted), unrestricted=_amount(unrestricted))
    monkeypatch.setattr(
        customer_accounts,
        "read_funding_availability",
        stand_in(customer_accounts.read_funding_availability, lambda *a, **k: found),
    )
    db = SimpleNamespace(scalar=lambda _query: Decimal(lanes))
    scope = SimpleNamespace(tenant_id=uuid4())
    got = customer_accounts._money_here(db, scope, uuid4())
    assert got == (Decimal(shown), Decimal(held))
