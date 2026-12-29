"""D-1003: who ends an employment without the payroll rights is told that
payroll has something, never what."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payroll_days
from dotmac_people.leaving import LEAVER_DUES, PAYROLL_HAS_SOMETHING

_STALE = "Pay of March 2030 is posted. It was worked out on: 20 days."
_LOAN = (SimpleNamespace(currency_code="XTS"), Decimal("1234.50"))


class _Db:
    """Answers the one question ``account_missing`` asks: the pay account."""

    def __init__(self, account: object) -> None:
        self.account = account

    def scalar(self, statement: object) -> object:
        return self.account


def _ctx(*rights: str, actor: UUID | None = None, db: object = None) -> ListContext:
    return ListContext(
        db,
        uuid4(),
        None,
        str(actor or uuid4()),
        datetime.now(UTC),
        permissions=frozenset(rights),
        audience=STAFF,
    )


@pytest.fixture
def due(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    held: dict[str, list] = {"stale": [_STALE], "loans": [_LOAN]}
    monkeypatch.setattr(
        payroll_days,
        "stale_pay",
        stand_in(payroll_days.stale_pay, lambda *a: list(held["stale"])),
    )
    monkeypatch.setattr(
        payroll_days.pay,
        "open_loans",
        stand_in(payroll_days.pay.open_loans, lambda *a: list(held["loans"])),
    )
    return held


def test_without_the_rights_one_line_and_no_figure(due: dict[str, list]) -> None:
    said = payroll_days.owing(_ctx(), uuid4())
    assert said == [PAYROLL_HAS_SOMETHING]
    assert payroll_days.stale_shown(_ctx(), uuid4()) == [PAYROLL_HAS_SOMETHING]


def test_each_part_under_its_own_right(due: dict[str, list]) -> None:
    loans_only = payroll_days.owing(_ctx("payroll.loan.read"), uuid4())
    assert loans_only == ["Loan: XTS 1,234.50 still owed", PAYROLL_HAS_SOMETHING]
    runs_only = payroll_days.owing(_ctx("payroll.run.read"), uuid4())
    assert runs_only == [_STALE, PAYROLL_HAS_SOMETHING]
    both = _ctx("payroll.run.read", "payroll.loan.read")
    assert payroll_days.owing(both, uuid4()) == [
        _STALE,
        "Loan: XTS 1,234.50 still owed",
    ]


def test_nothing_owed_says_nothing(due: dict[str, list]) -> None:
    due["stale"], due["loans"] = [], []
    assert payroll_days.owing(_ctx(), uuid4()) == []
    assert payroll_days.stale_shown(_ctx(), uuid4()) == []


def test_a_missing_account_is_said_to_its_right_or_to_themselves() -> None:
    person, nothing = uuid4(), _Db(None)
    assert payroll_days.account_missing(_ctx(db=nothing), person) == [
        (PAYROLL_HAS_SOMETHING, "")
    ]
    for viewer in (
        _ctx("payroll.pay_account.read", db=nothing),
        _ctx(actor=person, db=nothing),
    ):
        assert payroll_days.account_missing(viewer, person) == [
            ("Bank account", "not given")
        ]


def test_payroll_says_which_rights_the_page_must_ask() -> None:
    # without these in the page's ``asks_rights`` nobody would ever see a line
    (dues,) = [
        c.entry for c in payroll_days.module.contributions if c.point == LEAVER_DUES
    ]
    assert set(dues.asks_rights) == {"payroll.run.read", "payroll.loan.read"}
