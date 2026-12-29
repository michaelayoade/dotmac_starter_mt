"""What the three switches of money wait for: leave is paid once and is no part
of a day's pay, a run nobody made takes two people."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_payroll import pay, worked
from dotmac_payroll.records import Source


def _rule(code: str) -> SimpleNamespace:
    return SimpleNamespace(component_code=code, component_kind="earning")


def test_money_for_leave_is_no_part_of_a_days_pay() -> None:
    sources = {
        "ENCASHED": SimpleNamespace(source=Source.LEAVE_PAID),
        "LEFT": SimpleNamespace(source=Source.UNUSED_LEAVE),
    }
    done = ((_rule("BASE"), 0), (_rule("ENCASHED"), 0), (_rule("LEFT"), 0))
    full = (Decimal(220000), Decimal(50000), Decimal(100000))
    assert worked.earnings(done, full, sources) == Decimal(220000)


class _Db:
    def __init__(self, run) -> None:
        self.run = run

    def scalar(self, _query):
        return self.run


def test_a_run_nobody_made_is_checked_by_another_than_approves() -> None:
    me, other = uuid4(), uuid4()
    for checked in (None, me):
        run = SimpleNamespace(created_by_id=pay.NOBODY, checked_by_id=checked)
        with pytest.raises(pay.Refused):
            pay._two_looked(_Db(run), uuid4(), uuid4(), me)
    run = SimpleNamespace(created_by_id=pay.NOBODY, checked_by_id=other)
    pay._two_looked(_Db(run), uuid4(), uuid4(), me)


def test_a_persons_own_draft_needs_no_check() -> None:
    run = SimpleNamespace(created_by_id=uuid4(), checked_by_id=None)
    pay._two_looked(_Db(run), uuid4(), uuid4(), uuid4())
