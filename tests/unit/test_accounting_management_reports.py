"""Changes in equity and the management accounts add up (not run)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import management_reports, reports
from dotmac_accounting.contracts import AccountClass
from dotmac_kernel.testing.stand_ins import stand_in


def _total(code, account_class, net):
    net = Decimal(net)
    return reports.AccountTotal(
        uuid4(),
        code,
        f"Made-up {code}",
        account_class,
        False,
        max(net, Decimal(0)),
        max(-net, Decimal(0)),
    )


def test_each_line_of_equity_goes_from_its_start_to_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capital = AccountClass.EQUITY
    revenue = AccountClass.REVENUE
    said = {
        # opening, closing and the period's own lines
        "opened": (_total("3000", capital, "-100"),),
        "closed": (_total("3000", capital, "-150"), _total("4000", revenue, "-40")),
        "moved": (_total("3000", capital, "-50"), _total("4000", revenue, "-40")),
    }

    def totals(db, scope, *, until, since=None, closing_entries=True, value_ids=None):
        if not closing_entries:
            return said["moved"]
        return said["closed" if until == date(2026, 6, 30) else "opened"]

    monkeypatch.setattr(reports, "account_totals", totals)
    rows = list(
        management_reports.changes_in_equity(
            None, None, since=date(2026, 1, 1), until=date(2026, 6, 30)
        )
    )
    assert [(r["code"], r["opening"], r["closing"]) for r in rows] == [
        ("3000", 100, 150),
        ("", 0, 40),
        ("", 0, 0),
    ]
    assert [r["closed_over"] for r in rows] == [0, 0, 0]
    assert (rows[0]["other_changes"], rows[1]["result_of_period"]) == (50, 40)


def test_a_budget_with_nothing_posted_is_a_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spent = _total("5000", AccountClass.EXPENSE, "0")
    monkeypatch.setattr(
        reports, "account_totals", stand_in(reports.account_totals, lambda *a, **k: ())
    )
    monkeypatch.setattr(
        management_reports,
        "_year_of",
        stand_in(
            management_reports._year_of,
            lambda *a: SimpleNamespace(start_date=date(2026, 1, 1)),
        ),
    )
    monkeypatch.setattr(
        management_reports,
        "_budget_only",
        lambda db, scope, ids: {spent.account_id: spent},
    )
    monkeypatch.setattr(
        management_reports,
        "_budgeted",
        stand_in(
            management_reports._budgeted, lambda *a: {spent.account_id: Decimal("900")}
        ),
    )
    monkeypatch.setattr(
        management_reports,
        "_version",
        stand_in(management_reports._version, lambda *a: "Not approved"),
    )
    rows = list(
        management_reports.management_accounts(None, None, until=date(2026, 6, 30))
    )
    assert [(r["code"], r["year_to_date"]) for r in rows] == [("5000", 0)]
