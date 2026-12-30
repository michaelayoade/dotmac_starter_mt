"""A role line gets the company's account, or the booking is refused."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_accounting import roles
from dotmac_kernel.booking import LedgerRefusal, Line


def test_lines_with_accounts_are_left_alone() -> None:
    lines = (Line(uuid4(), debit=Decimal(1)), Line(uuid4(), credit=Decimal(1)))
    assert roles.with_accounts(None, uuid4(), "billing", None, lines) is lines


def test_a_role_nobody_mapped_is_refused() -> None:
    lines = (Line(role="receivable", debit=Decimal(1)),)
    with pytest.raises(LedgerRefusal, match="No accounts are set"):
        roles.with_accounts(None, uuid4(), "billing", None, lines)


def test_tax_due_at_issue_nets_to_one_line_or_none() -> None:
    account, group = uuid4(), ("tax_code_id", "t", "2026-08-01")
    both = [
        roles._Found(Line(account, debit=Decimal(5)), account, group),
        roles._Found(Line(account, credit=Decimal(5)), account, group),
    ]
    assert roles._netted(both) == []
    both[1] = roles._Found(Line(account, credit=Decimal(7)), account, group)
    (one,) = roles._netted(both)
    assert (one.line.debit, one.line.credit) == (Decimal(0), Decimal(2))


@pytest.mark.parametrize(
    "keys",
    [
        (("revenue_class", "x"),),
        (("tax_code_id", "t"), ("document_issued_on", "2026-08-01")),
        (("destination", "bank"),),
        (("asset_category", "vehicles"),),
    ],
)
def test_the_keys_go_with_the_role_when_the_account_is_filled_in(keys) -> None:
    """D-2173."""
    account = uuid4()
    line = Line(role="revenue", keys=keys, debit=Decimal(1))
    filled = roles._filled(roles._Found(line, account))
    assert (filled.account_id, filled.role, filled.keys) == (account, "", ())
